"""Reviewed global exceptions for exact duty pairs; not general rule bypass."""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from dataclasses import replace
from collections import defaultdict
from itertools import combinations
import json
from uuid import UUID
from sqlalchemy import select, delete
from roster_core.command_identity import normalize_command_id
from roster_core.dated_draft import DutyCommitment
from roster_core.publication import PublicationId, PublicationError, correct_publication, effective_occupancy
from roster_core.schedule_draft import encode_draft, edit_draft
from roster_policy.configurable import row_for_seat
from nicegui_app.services.dated_document import service_display_fields
from roster_core.occupancy_exception import OccupancyException, fact_for, accepts, canonical, pair_rules
from roster_core import assignment_exception as assignment_rules
from nicegui_app.persistence.member_exchanges import ACTIVE, assignment, finish, same_assignment, schedule_scope
from nicegui_app.persistence.models import (
    DatedPersonRecord, ExchangeEventRecord, MemberExchangeRecord, PersonNoticeRecord, PublicationOccupancyRecord,
    ReciprocalObligationRecord, TeamMembershipRecord,
)
from nicegui_app.persistence.occupancy_proofs import OPERATION, validate_stored
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.member_exchange_validation import seat, seat_value
from nicegui_app.services.member_security import digest
from nicegui_app.services.phase_b import review_overlap
from roster_core.publication_notice import UNCHANGED, notice_change
from nicegui_app.services import member_availability_coordination as publications
from nicegui_app.services.study_exception_scope import administrative_scope, plan_in_year, require_request_scope
from nicegui_app.services.workflow_types import WorkflowConflictError


def intent(rows):
    if type(rows) not in (list, tuple) or not 1 <= len(rows) <= 40:
        raise ValueError("Review one to forty explicit assignment changes.")
    parsed = []
    for row in rows:
        if type(row) is not dict or set(row) != {"scheduleId", "version", "seat", "personId"}:
            raise ValueError("Each change needs its exact publication version, seat and chosen person or vacancy.")
        PublicationId(row["scheduleId"])
        if type(row["version"]) is not int or row["version"] < 1 or (row["personId"] is not None and
                (type(row["personId"]) is not str or not 1 <= len(row["personId"]) <= 64)):
            raise ValueError("Choose actual IDs and a positive version.")
        key = seat(row["seat"])
        parsed.append((row["scheduleId"], row["version"], key, row["personId"]))
    if len({(identity, key) for identity, _, key, _ in parsed}) != len(parsed):
        raise ValueError("Do not repeat an outgoing assignment.")
    return tuple(sorted(parsed, key=lambda item: (item[0], item[2].value)))


def administrative_warnings(portal, session, selected, by_id, *, direct, request_source=None):
    """Use the same source seats as ordinary registration and proposal invalidation."""
    from nicegui_app.services.member_exchanges import utc
    from nicegui_app.services.publication_transfer import head_registration_deadline

    warnings = []
    # A linked application has its own consent and cutoff. Only an unlinked
    # replacement is compared against the ordinary offline registration route.
    if request_source is not None:
        direct = False
    for identity, changes in selected.items():
        current = by_id[identity]
        if not direct or current.plan.schedule.mode.value != "weekly":
            continue
        for cell in current.plan.cells:
            if cell.key not in changes or cell.state != "assigned" or changes[cell.key] in {None, cell.prefect_id}:
                continue
            # Ordinary Head coverage of this occupied seat records an offline
            # agreement and must be registered before the duty starts.
            capture = dict(identity=identity, version=current.version, kind="coverage", source=cell.key.value)
            cutoff = head_registration_deadline(portal._workflow, session, capture)
            warnings.append(dict(rule="offline_agreement", scheduleId=identity, seat=cell.key.value,
                                 previousPerson=cell.prefect_id, nextPerson=changes[cell.key],
                                 cutoff=utc(cutoff), cutoffPassed=portal._workflow._now() >= cutoff))
    requests = session.scalars(select(MemberExchangeRecord).where(
        MemberExchangeRecord.status.in_(ACTIVE), schedule_scope(set(selected))).order_by(MemberExchangeRecord.id))
    for request in requests:
        impacted = []
        for before in json.loads(request.document)["before"]:
            identity = before.get("scheduleId", request.schedule_id)
            duty = seat({key: before[key] for key in ("date", "post", "seatIndex")})
            if duty in selected.get(identity, {}) and before["personId"] != selected[identity][duty]:
                impacted.append(dict(scheduleId=identity, seat=duty.value))
        if impacted:
            require_request_scope(portal, session, request.id)
            warnings.append(dict(rule="pending_request", requestId=request.id, version=request.version,
                                 status=request.status, cutoff=utc(request.final_deadline), seats=impacted))
    return warnings


RETURN_DISPOSITIONS = frozenset({"RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN", "RECIPROCAL_RECONFIRM", "REVERSAL"})
RETIRE_OPERATION = "system_return_request_retired"
RETIRE_BASIS = "system_administrator_override"


def request_exception_stage(session, request):
    """Current published proposals may inform a fresh administrative arrangement."""
    document = json.loads(request.document)
    kind = document.get("kind")
    if request.draft_id:
        return False
    if kind in {"RECIPROCAL_RETURN", "REVERSAL"}:
        # The live return/restoration owners still verify the original scope.
        # A terminal proposal can only lead to a fresh review of current duties.
        return request.status in ACTIVE
    if kind not in (None, "DIRECT", "ONE_WAY_COVER"):
        return False
    if request.status in (*ACTIVE, "EXPIRED"):
        return True
    last = session.get(ExchangeEventRecord, (request.id, request.version)) if request.status == "INVALIDATED" else None
    return bool(last and last.actor_basis == "final_cutoff")


class SystemOccupancy:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def page(self, *, page=1, publication=None):
        principal = self.portal._guard()
        if type(page) is not int or page < 1:
            raise ValueError("Choose a positive page.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, scope = administrative_scope(self.portal, session, principal)
            year = scope["yearStart"]
            pinned = PublicationId(publication) if publication is not None else None
            values = sorted((value for value in self.workflow._current_publications(session)
                             if value.status == "published" and plan_in_year(value.plan, year)),
                            key=lambda value: (value.identity == pinned, value.plan.schedule.dates[0], value.identity.value),
                            reverse=True)
            if pinned is not None and (not values or values[0].identity != pinned):
                raise PermissionError("Choose a current published duty in the selected Study school year.")
            return {"scope": scope, "page": page, "hasNext": len(values) > page*20, "publications": [{"id": value.identity.value, "version": value.version,
                "mode": value.plan.schedule.mode.value, "start": value.plan.schedule.dates[0].isoformat(),
                "cells": [{"seat": {"date": cell.key.duty_date.isoformat(), "post": cell.key.business.value,
                    "seatIndex": cell.key.seat_index}, **service_display_fields(value.plan, cell.key),
                    "key": cell.key.value, "personId": cell.prefect_id,
                    "name": cell.prefect_name, "exceptions": [grant.payload() for grant in value.plan.occupancy_exceptions
                        if grant.anchor.seat == cell.key]} for cell in value.plan.cells if cell.state in {"assigned", "vacant"}]}
                for value in values[(page-1)*20:page*20]]}

    def people_for_seat(self, identity, version, target, *, query=""):
        if type(query) is not str or len(query) > 120:
            raise ValueError("Choose a search term of up to 120 characters.")
        principal = self.portal._guard()
        key = seat(target)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, scope = administrative_scope(self.portal, session, principal)
            source = self.workflow._read_publication(session, PublicationId(identity))
            if not plan_in_year(source.plan, scope["yearStart"]):
                raise PermissionError("Choose a duty in the current Study school year.")
            if type(version) is not int or source.version != version or source.status != "published" or not any(
                    c.key == key and c.state in {"assigned", "vacant"} for c in source.plan.cells):
                raise WorkflowConflictError("Reload and choose a current open duty.")
            member = DatedPersonRecord
            rows = session.execute(select(member.id, member.name_zh).where(member.team_id == scope["teamId"],
                member.year_start == scope["yearStart"], member.active.is_(True),
                member.starts_on <= key.duty_date, member.ends_before > key.duty_date,
                member.name_zh.contains(query.strip(), autoescape=True)).order_by(member.name_zh, member.id).limit(20))
            return [{"id": person_id, "name": name} for person_id, name in rows]

    def _request_arrangement(self, session, identity, expected_version):
        from nicegui_app.services.member_exchanges import utc

        if type(identity) is not str or str(UUID(identity)) != identity:
            raise ValueError("Choose an exact request ID.")
        if self.portal._study_scope.selection is None:
            raise PermissionError("Select the Study Prefects work scope before acting on this request.")
        require_request_scope(self.portal, session, identity)
        request = session.get(MemberExchangeRecord, identity)
        if (type(expected_version) is not int or request.version != expected_version
                or not request_exception_stage(session, request)):
            raise WorkflowConflictError("Refresh the request. Its current stage cannot use this exception.")
        document = json.loads(request.document)
        kind = document.get("kind")
        obligation = None
        if kind == "RECIPROCAL_RETURN":
            from nicegui_app.services.member_returns import validate_link
            obligation = validate_link(self.workflow, session, request, document)
        elif kind == "REVERSAL":
            from nicegui_app.services.member_reversals import check_source
            _, obligation = check_source(self.workflow, session, document)

        def key(row):
            return row.get("scheduleId", request.schedule_id), seat(seat_value(row))

        baseline = {key(row): row for row in document["before"]}
        current = {schedule: self.workflow._read_publication(session, PublicationId(schedule))
                   for schedule in sorted({schedule for schedule, _ in baseline})}
        changes, previous = [], []
        for row in document["after"]:
            schedule, duty = key(row)
            value = current[schedule]
            before = baseline[schedule, duty]
            actual = assignment(value, duty)
            if not same_assignment({k: v for k, v in before.items() if k != "scheduleId"}, actual):
                raise WorkflowConflictError("An original duty changed. Review the current roster before making an arrangement.")
            changes.append(dict(scheduleId=schedule, version=value.version, seat=seat_value(row), personId=row["personId"]))
            previous.append(before)
        if len(changes) != len(baseline):
            raise WorkflowConflictError("An administrative arrangement must review every original duty.")
        intent(changes)
        now = self.workflow._now()
        return dict(requestId=identity, version=request.version, status=request.status, kind=kind or "DIRECT",
                    proposalDigest=digest(document),
                    obligation={"id": obligation.id, "version": obligation.version, "status": obligation.status} if obligation else None,
                    replyCutoff=utc(request.reply_deadline), finalCutoff=utc(request.final_deadline),
                    replyClosed=bool(request.reply_deadline and now >= request.reply_deadline and
                                     request.status in {"WAITING_RECIPIENT", "EXPIRED"}),
                    finalClosed=bool(request.final_deadline and now >= request.final_deadline),
                    changes=changes, before=previous, after=document["after"])

    def request_arrangement(self, identity, expected_version):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            administrative_scope(self.portal, session, self.portal._guard())
            source = self._request_arrangement(session, identity, expected_version)
            return self._review(session, self.portal._guard(), source["changes"], "occupancy-preview", True,
                                request_source=source)[0]

    def _retirement(self, session, identity, version):
        if not self.portal._study_scope.selection:
            raise PermissionError("Select the current Study workspace before closing a request.")
        require_request_scope(self.portal, session, identity)
        request = session.get(MemberExchangeRecord, identity)
        document = json.loads(request.document)
        if (type(version) is not int or request.version != version or request.status not in ACTIVE
                or document.get("kind") not in RETURN_DISPOSITIONS):
            raise WorkflowConflictError("Review the current pending return or restoration before closing it.")
        obligation_id = document.get("obligationId") or document.get("originalRequestId")
        obligation = session.get(ReciprocalObligationRecord, obligation_id)
        linked = document["kind"] != "REVERSAL"
        if linked and (obligation is None or obligation.return_request_id != request.id
                       or obligation.status not in {"RETURN_PROPOSED", "UNFULFILLED"}):
            raise WorkflowConflictError("The obligation no longer points to this pending return.")
        related = []
        if linked and obligation.waiver_request_id:
            waiver = session.get(MemberExchangeRecord, obligation.waiver_request_id)
            if waiver is not None and waiver.status in ACTIVE:
                require_request_scope(self.portal, session, waiver.id)
                related.append({"id": waiver.id, "version": waiver.version, "status": waiver.status})
        value = {"id": request.id, "version": request.version, "status": request.status, "kind": document["kind"],
                 "proposalDigest": digest(document), "draftId": request.draft_id, "scheduleId": request.schedule_id,
                 "assignments": document["before"], "obligationId": obligation.id if obligation else None,
                 "obligationVersion": obligation.version if obligation else None,
                 "releasesReturnRequest": linked, "relatedWaivers": related}
        return value, request, obligation

    def review_retirement(self, identity, version):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor, scope = administrative_scope(self.portal, session, principal)
            value, _, _ = self._retirement(session, identity, version)
            review = {**value, "scope": scope, "actorEvidence": actor.evidence()}
            return {**review, "fingerprint": digest(review)}

    def retire_request(self, identity, *, version, fingerprint, confirmed, command_id, reason=""):
        if confirmed is not True or type(reason) is not str or len(reason) > 2000:
            raise ValueError("Explicitly confirm closing this request. Reason is optional.")
        principal = self.portal._guard()
        command_id = normalize_command_id(command_id)

        def authorize(session):
            if not self.portal._study_scope.selection:
                raise PermissionError("Select the current Study workspace.")
            administrative_scope(self.portal, session, principal, command=command_id)
            require_request_scope(self.portal, session, identity)

        def perform(session):
            actor, scope = administrative_scope(self.portal, session, principal)
            current, request, obligation = self._retirement(session, identity, version)
            review = {**current, "scope": scope, "actorEvidence": actor.evidence()}
            if digest(review) != fingerprint:
                raise WorkflowConflictError("The pending request, obligation or authority changed. Review again.")
            evidence = {"cause": "system_request_retired", "previousStatus": request.status, "reviewedVersion": version,
                        "scope": scope, "proposalDigest": current["proposalDigest"], "reviewFingerprint": fingerprint,
                        "obligationId": current["obligationId"], "reason": reason, "counterpartConsent": False,
                        "dutiesUnchanged": True}
            finish(session, request, "INVALIDATED", actor_id=actor.account.id, basis=RETIRE_BASIS,
                   command_id=command_id, now=self.workflow._now(),
                   evidence={key: value for key, value in evidence.items() if key != "reason"})
            related = []
            for previous in current["relatedWaivers"]:
                waiver = session.get(MemberExchangeRecord, previous["id"])
                if waiver.status != "INVALIDATED" or waiver.version != previous["version"] + 1:
                    raise WorkflowConflictError("The linked waiver changed during request closure.")
                related.append({"id": waiver.id, "version": waiver.version, "status": waiver.status})
            return {**evidence, "id": identity, "version": request.version, "status": request.status,
                    "retiredWaivers": related,
                    "obligation": ({"id": obligation.id, "version": obligation.version, "status": obligation.status}
                                   if obligation else None),
                    "publications": [], "notificationRecorded": True}

        return self.portal._observed_command(RETIRE_OPERATION, command_id, {
            "id": identity, "version": version, "fingerprint": fingerprint, "reason": reason},
            perform, system_admin=True, authorize_before_claim=authorize)

    def _review(self, session, principal, changes, command_id, administrative=False, *, request_source=None):
        if type(administrative) is not bool:
            raise ValueError("Choose an explicit administrative arrangement.")
        actor, scope = administrative_scope(self.portal, session, principal)
        year = scope["yearStart"]
        current = self.workflow._current_publications(session)
        by_id = {value.identity.value: value for value in current}
        selected = {}
        entries = intent(changes)
        people = {person for _, _, _, person in entries if person is not None}
        retained_seats = set()
        memberships = {row.id: row for row in session.scalars(select(DatedPersonRecord).where(
            DatedPersonRecord.team_id == scope["teamId"], DatedPersonRecord.year_start == year,
            DatedPersonRecord.active.is_(True), DatedPersonRecord.id.in_(people)))}
        for identity, version, key, person in entries:
            if person is not None:
                member = memberships.get(person)
                if member is None or not member.starts_on <= key.duty_date < member.ends_before:
                    raise WorkflowConflictError("The chosen person no longer has an active Study membership for this duty date.")
            old = by_id.get(identity)
            if old is None or not plan_in_year(old.plan, year):
                raise PermissionError("Choose a published Study duty in the current school year.")
            if old.status != "published" or old.version != version:
                raise WorkflowConflictError("A selected publication changed. Reload before reviewing.")
            cell = next((item for item in old.plan.cells if item.key == key), None)
            if cell is None or cell.state not in {"assigned", "vacant"}:
                raise ValueError("Choose an open assignment, not a closed slot.")
            if cell.prefect_id == person:
                if person is None or not administrative or not self.portal._study_scope.selection:
                    raise ValueError("Choose an actual change or explicitly review an assigned external overlap.")
                retained_seats.add((identity, key))
            selected.setdefault(identity, {})[key] = person
        # This is an in-memory proposal, never a writable preview or persisted bypass.
        proposed = {identity: replace(value.plan, cells=tuple(replace(cell, prefect_id=selected[identity][cell.key],
            state="assigned" if selected[identity][cell.key] else "vacant") if cell.key in selected[identity] else cell
            for cell in value.plan.cells)) if identity in selected else value.plan for identity, value in by_id.items()}
        facts = [fact_for(proposed[identity], identity, cell) for identity, value in by_id.items()
                 if value.status == "published" for cell in proposed[identity].cells if cell.state == "assigned"]
        known = tuple(grant for value in current for grant in value.plan.occupancy_exceptions)
        additions, conflicts = {}, []
        grouped = defaultdict(list)
        for fact in facts:
            grouped[fact.person_id].append(fact)
        for left, right in (pair for group in grouped.values() for pair in combinations(group, 2)):
            if not pair_rules(left, right, plan=proposed[left.schedule_id]) or accepts(known, left, right):
                continue
            first = OccupancyException(left, right, command_id, by_id[left.schedule_id].version)
            second = OccupancyException(right, left, command_id, by_id[right.schedule_id].version)
            additions.setdefault(left.schedule_id, []).append(first)
            additions.setdefault(right.schedule_id, []).append(second)
            conflicts.append({"assignments": [left.payload(), right.payload()], "rules": list(first.rules),
                              "resolution": "explicit_system_administrator_exception"})
        affected = sorted(set(selected) | set(additions))
        if any(not plan_in_year(by_id[identity].plan, year) for identity in affected):
            raise PermissionError("The requested exception would also change a roster outside this school year.")
        prepared, input_evidence, external_reviews = [], [], []
        accepted_retained = set()
        blockers = []
        try:
            for identity in affected:
                original = by_id[identity]
                people, leaves, _ = self.workflow._publication_inputs(session, original.plan, exclude=original.identity, publications=current)
                by_person = {person.id: person for person in people}
                rule_grants = []
                for cell in proposed[identity].cells:
                    if cell.key not in selected.get(identity, {}) or cell.state != "assigned" or cell.prefect_id not in by_person:
                        continue
                    person = by_person[cell.prefect_id]
                    anchor = fact_for(proposed[identity], identity, cell)
                    external, overlap = review_overlap(proposed[identity], cell, person, anchor)
                    if overlap:
                        row = row_for_seat(original.plan.schedule, cell.key)
                        external_reviews.append({**overlap, "name": person.name, "room": row.room})
                    if external and not assignment_rules.accepts_external(original.plan, cell, person, external.hard):
                        if not administrative or not self.portal._study_scope.selection:
                            blockers.append("external_overlap_requires_administrative_scope")
                        else:
                            rule_grants.append(assignment_rules.AssignmentException(
                                anchor, ("external_overlap",), command_id, original.version, external))
                            conflicts.append({"assignments": [anchor.payload()], "rules": ["external_overlap"],
                                              "resolution": "explicit_system_administrator_exception"})
                            if (identity, cell.key) in retained_seats:
                                accepted_retained.add((identity, cell.key))
                    if (identity, cell.key) not in retained_seats:
                        rules = assignment_rules.violations(proposed[identity], cell, person, leaves)
                        if "training" in rules:
                            blockers.append("training_required")
                            raise ValueError("Required service training is unavailable on the duty date.")
                        if rules:
                            rule_grants.append(assignment_rules.AssignmentException(anchor, rules, command_id, original.version))
                            conflicts.append({"assignments": [anchor.payload()], "rules": list(rules),
                                              "resolution": "explicit_system_administrator_exception"})
                # Remove exactly the schedules replaced together; all unrelated
                # occupancy remains, and the complete final set is checked below.
                dates = set(original.plan.schedule.dates)
                if original.plan.schedule.mode.value == "weekly" and original.plan.custom is not None:
                    from nicegui_app.services.custom_workflow import context_dates
                    dates = set(context_dates(dates))
                occupied = tuple(DutyCommitment.from_occupied(row) for row in effective_occupancy(current)
                    if row.schedule_id.value not in affected and row.duty_date in dates and row.person_id in {person.id for person in people})
                changes_for_roster = {key: person for key, person in selected.get(identity, {}).items()
                                      if (identity, key) not in retained_seats}
                updated = correct_publication(original, changes_for_roster, reason="Direct administrative arrangement" if administrative else "Explicit administrative occupancy exception",
                    command_id=publications.child_command(command_id, identity), people=people, leaves=leaves, occupied=occupied,
                    retained_weekdays=current_retentions(session, original), occupancy_exceptions=canonical(additions.get(identity, ())),
                    assignment_exceptions=assignment_rules.canonical(rule_grants),
                    **ordinary_history_arguments(original.plan, tuple(item for item in current
                        if item.identity.value not in affected), exclude=original.identity, session=session))
                prepared.append((original, updated))
                # Frozen resolved availability/membership is part of the fingerprint.
                normalized = tuple(replace(grant, command_id="occupancy-preview") if grant.command_id == command_id else grant
                                   for grant in updated.plan.occupancy_exceptions)
                normalized_rules = tuple(replace(grant, command_id="occupancy-preview") if grant.command_id == command_id else grant
                    for grant in updated.plan.assignment_exceptions)
                input_evidence.append([identity, digest(encode_draft(replace(updated.plan, occupancy_exceptions=normalized,
                    assignment_exceptions=normalized_rules)))])
            final = {**by_id, **{value.identity.value: value for _, value in prepared}}
            occupancy = effective_occupancy(tuple(final.values()))
            refreshed = []
            for original, updated in prepared:
                dates = set(updated.plan.schedule.dates)
                if updated.plan.schedule.mode.value == "weekly" and updated.plan.custom is not None:
                    from nicegui_app.services.custom_workflow import context_dates
                    dates = set(context_dates(dates))
                occupied = tuple(DutyCommitment.from_occupied(row) for row in occupancy if row.schedule_id != updated.identity
                    and row.duty_date in dates and row.person_id in {person.id for person in updated.plan.people})
                refreshed.append((original, replace(updated, plan=edit_draft(updated.plan, {}, occupied=occupied,
                    **ordinary_history_arguments(updated.plan, tuple(final.values()), exclude=updated.identity, session=session)))))
            prepared = refreshed
        except (PublicationError, ValueError):
            if "training_required" not in blockers:
                blockers.append("non_occupancy_rule_blocked")
            prepared = []
        if retained_seats - accepted_retained:
            blockers.append("retained_duty_has_no_new_external_overlap")
        warnings = administrative_warnings(self.portal, session, selected, by_id, direct=administrative,
                                           request_source=request_source)
        if warnings and not administrative:
            blockers.append("review_pending_request_override")
        if not conflicts and not warnings and request_source is None:
            blockers.append("no_new_occupancy_exception")
        effect = {"scope": scope, "changes": list(changes),
            "versions": [[identity, by_id[identity].version, digest(encode_draft(by_id[identity].plan))] for identity in affected],
            "actorEvidence": actor.evidence(), "conflicts": conflicts, "blockers": blockers,
            "administrative": administrative, "procedureWarnings": warnings,
            "inputs": input_evidence, "nextActor": "system_administrator", "counterpartConsent": False,
            "externalOverlaps": external_reviews, "dutiesChanged": any(notice_change(old, new)[0] != UNCHANGED
                                                                     for old, new in prepared)}
        if request_source is not None:
            effect["requestSource"] = request_source
        from roster_policy.configurable import CustomBusinessId
        labels = {row.business.value: row.business_name for plan in proposed.values()
                  for row in plan.schedule.rows if isinstance(row.business, CustomBusinessId)}
        if labels:
            effect['postLabels'] = labels
            effect['sourcePostLabels'] = {identity: {row.business.value: row.business_name
                for row in plan.schedule.rows if isinstance(row.business, CustomBusinessId)}
                for identity, plan in proposed.items()}
        # Localised choice labels decorate the reviewed result after its consent
        # fingerprint; they do not alter canonical administrative decisions.
        from nicegui_app.services.dated_document import service_label_maps
        chinese = {identity: names for identity, plan in proposed.items()
                   if (names := service_label_maps(plan).get('postLabelsZh'))}
        return {**effect, "fingerprint": digest(effect), **({
            'sourcePostLabelsZh': chinese,
            'postLabelsZh': {key: value for names in chinese.values() for key, value in names.items()},
        } if chinese else {})}, prepared

    def preview(self, changes, *, administrative=False):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._review(session, principal, changes, "occupancy-preview", administrative)[0]

    def apply(self, changes, *, fingerprint, confirmed, command_id, reason="", administrative=False, request_ref=None):
        if confirmed is not True or type(reason) is not str or len(reason) > 2000:
            raise ValueError("Explicitly confirm the accepted conflict. Reason is optional.")
        principal = self.portal._guard()
        command_id = normalize_command_id(command_id)
        def action(session):
            source = self._request_arrangement(session, *request_ref) if request_ref is not None else None
            if source is not None and (administrative is not True or intent(changes) != intent(source["changes"])):
                raise WorkflowConflictError("The reviewed administrative arrangement no longer matches the request.")
            review, prepared = self._review(session, principal, changes, command_id, administrative, request_source=source)
            if review["fingerprint"] != fingerprint or review["blockers"]:
                raise WorkflowConflictError("The reviewed authority, input or arrangements changed, or another rule blocks the change.")
            notices = {cell.prefect_id for original, value in prepared for cell in original.plan.cells + value.plan.cells
                if cell.prefect_id and any(key == cell.key for identity, _, key, _ in intent(changes) if identity == value.identity.value)}
            grants = [grant.payload() for _, value in prepared for grant in value.plan.occupancy_exceptions if grant.command_id == command_id]
            rule_grants = [grant.payload() for _, value in prepared for grant in value.plan.assignment_exceptions if grant.command_id == command_id]
            notices.update(grant[0][2] for grant in grants)
            day = member_business_time(session).membership_date
            notices.update(session.scalars(select(TeamMembershipRecord.person_id).where(TeamMembershipRecord.team_id == "study_prefects",
                TeamMembershipRecord.active.is_(True), TeamMembershipRecord.role_code == "head",
                TeamMembershipRecord.starts_on <= day, TeamMembershipRecord.ends_before > day)))
            for original, value in prepared:
                record, replay = self.workflow._claim_operation_command(session, operation_type="publication_corrected", command_id=value.command_id,
                    payload={"parentCommand": command_id, "scheduleId": value.identity.value, "expectedVersion": original.version})
                if replay is not None:
                    raise WorkflowConflictError("An exception child exists without its atomic parent.")
                receipt = publications.publication_receipts(((original, value),))[0]
                self.workflow._commit_operation_command(session, record=record,
                    result={key: val for key, val in receipt.items() if key != "commandId"}, roster_week_id=None)
                self.workflow._store_publication(session, original, value, pending_occupancy_command=command_id)
            for warning in review["procedureWarnings"]:
                if warning["rule"] == "pending_request":
                    request = session.get(MemberExchangeRecord, warning["requestId"])
                    if request.status != "INVALIDATED" or request.version != warning["version"] + 1:
                        raise WorkflowConflictError("The reviewed proposal was not invalidated with its changed assignment.")
            # Each child already owns its private roster notice. Only add a parent
            # notice for affected people or Heads who did not receive a child notice.
            child_commands = [value.command_id for _, value in prepared]
            notices.difference_update(session.scalars(select(PersonNoticeRecord.person_id).where(
                PersonNoticeRecord.command_id.in_(child_commands),
                PersonNoticeRecord.kind.in_(("roster_revised", "cross_team_overlap_exception")))))
            if not review["dutiesChanged"]:
                notices.clear()
            for person in notices:
                session.add(PersonNoticeRecord(event_id=digest([command_id, OPERATION]), person_id=person,
                    kind=OPERATION, command_id=command_id, created_at=self.workflow._now()))
            return {"publications": publications.publication_receipts(prepared), "exceptions": grants, "assignmentExceptions": rule_grants,
                "conflicts": review["conflicts"], "administrative": administrative,
                "procedureWarnings": review["procedureWarnings"],
                "invalidatedRequests": [{"requestId": w["requestId"], "version": w["version"] + 1, "status": "INVALIDATED"}
                                        for w in review["procedureWarnings"] if w["rule"] == "pending_request"],
                "confirmed": True, "counterpartConsent": False,
                "reason": reason, "scope": review["scope"], "changes": review["changes"], "versions": review["versions"],
                "notificationRecorded": review["dutiesChanged"], "reviewFingerprint": fingerprint,
                "externalOverlaps": review["externalOverlaps"],
                **({"requestSource": source} if source is not None else {})}
        def verify_recorded(session, receipt):
            # Text-based proof readers must observe the just-recorded ORM parent.
            session.flush()
            self.workflow._current_publications(session)
        def authorize_targets(session):
            _, scope = administrative_scope(self.portal, session, principal, command=command_id)
            year = scope["yearStart"]
            if request_ref is not None:
                if self.portal._study_scope.selection is None:
                    raise PermissionError("Select the Study Prefects work scope before acting on this request.")
                require_request_scope(self.portal, session, request_ref[0])
            for identity in {row[0] for row in intent(changes)}:
                value = self.workflow._read_publication(session, PublicationId(identity))
                if not plan_in_year(value.plan, year):
                    raise PermissionError("This exception is outside the current Study school year.")
        return self.portal._command(OPERATION, command_id, {"changes": changes, "fingerprint": fingerprint, "reason": reason,
            **({"administrative": True} if administrative else {}),
            **({"requestRef": tuple(request_ref)} if request_ref is not None else {})}, action,
            system_admin=True, authorize_before_claim=authorize_targets, after_recorded=verify_recorded,
            recovery_children=lambda session, receipt: publications.backup_commands(self.workflow, session, receipt, parent_command=command_id))

    def rebuild_index(self, *, command_id):
        """Explicit derived-only reconstruction from verified current documents."""
        def action(session):
            current = self.workflow._current_publications(session)
            rows = effective_occupancy(current)
            session.execute(delete(PublicationOccupancyRecord))
            for item in rows:
                session.add(PublicationOccupancyRecord(person_id=item.person_id, duty_date=item.duty_date, mode=item.mode.value,
                    schedule_id=item.schedule_id.value, version=item.version, business=item.seat.business.value, seat_index=item.seat.seat_index,
                    team_id=item.team_id, start_minute=item.start_minute, end_minute=item.end_minute))
            return {"assignmentCount": len(rows), "sourceVersions": [[value.identity.value, value.version] for value in current],
                    "businessDocumentsUnchanged": True}
        return self.portal._command("occupancy_index_rebuilt", command_id, {}, action, system_admin=True)
