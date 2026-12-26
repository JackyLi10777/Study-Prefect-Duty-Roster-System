"""Departure is a membership change, not identity deletion or implied consent.

End-only and end-with-adjustments have deliberately different transaction
boundaries. Follow-up adjustment failure cannot undo an earlier termination.
"""
from nicegui_app.services.ordinary_history import ordinary_history_arguments, ranking_history_arguments
from datetime import date
from nicegui_app.services.dated_document import service_display_fields
from dataclasses import replace
import json
import re
from sqlalchemy import func, select, or_
from roster_core.publication import continuing_duty_fact, correct_publication, effective_occupancy
from roster_core.schedule_draft import encode_draft, edit_draft
from nicegui_app.persistence.models import (TeamMembershipRecord, TeamRecord, PersonRecord, PersonMergeRecord, PersonCorrectionRecord,
    PersonNoticeRecord, MemberAccountRecord, MemberExchangeRecord, ReciprocalObligationRecord, OperationCommandRecord)
from nicegui_app.persistence.coordination_models import MembershipDepartureRecord
from nicegui_app.persistence.member_exchanges import ACTIVE, finish
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.reciprocal import transition
from nicegui_app.services.member_authorization import member_business_time, resolve_actor
from nicegui_app.services.member_security import digest
from nicegui_app.services.identity_correction import record_data, encoded
from nicegui_app.services.obligation_ownership import parties
from nicegui_app.services.system_obligations import OUTSTANDING
from nicegui_app.services.member_exchange_validation import seat
from nicegui_app.services.member_exchanges import exchange_year_scope
from nicegui_app.services.member_reciprocal import obligation_year_scope
from nicegui_app.services.study_exception_scope import plan_in_year
from nicegui_app.services import member_availability_coordination as publications
from nicegui_app.services.workflow_types import WorkflowConflictError

WAIVER_ACTION = "DEPARTURE_OBLIGATION_WAIVED"
HEAD_BASIS = "team_head_departure_waiver"


def verified_departure_waiver(session, obligation, event):
    evidence = json.loads(event.evidence)
    command = session.get(OperationCommandRecord, event.command_id)
    receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
    proof = {"id": obligation.id, "version": event.version, "basis": event.actor_basis, "effectDigest": digest(evidence)}
    actor = evidence.get("actorEvidence", {})
    termination = session.get(MembershipDepartureRecord, evidence.get("departureId"))
    original = json.loads(termination.document) if termination else {}
    first = session.get(MemberExchangeRecord, obligation.id)
    scope = evidence.get("authorityMembership") or {}
    global_override = event.actor_basis == "system_administrator_override"
    authority = actor.get("globalGrantVersion") if global_override else actor.get("membershipVersion")
    if (command is None or command.operation_type not in {"membership_ended_with_adjustments", "departure_impacts_resolved"}
            or event.action != WAIVER_ACTION or event.actor_basis not in {HEAD_BASIS, "system_administrator_override"}
            or type(authority) is not int or authority < 1 or actor.get("accountId") != event.actor_id
            or receipt.get("actorEvidence") != actor or proof not in receipt.get("waivers", [])
            or evidence.get("counterpartConsent") is not False or evidence.get("confirmed") is not True
            or type(evidence.get("reason")) is not str
            or not termination or original.get("personId") not in evidence.get("currentOwners", [])
            or original.get("teamId") != "study_prefects" or obligation.status != "WAIVED"
            or receipt.get("departureId") != evidence.get("departureId")
            or first is None or evidence.get("originDigest") != digest(json.loads(first.document))
            or (not global_override and (scope.get("team_id") != original["teamId"] or scope.get("role_code") != "head"
                or scope.get("membership_id") != actor.get("membershipId") or scope.get("membership_version") != authority
                or original.get("roleCode") == "head"))):
        raise WorkflowConflictError("Departure waiver lacks its committed, scoped termination evidence.")
    from nicegui_app.services.member_exchanges import utc
    return {"version": event.version, "basis": event.actor_basis, "createdAt": utc(event.created_at), "evidence": evidence}


class MemberDepartures:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def _actor(self, session, authority, member):
        if authority not in {"team_head", "system_administrator"}:
            raise ValueError("Select the actual authority used for departure handling.")
        self.portal._study_scope.require_current()
        if member is None:
            raise PermissionError("The selected membership is unavailable.")
        if self.portal._study_scope.selection or authority == "team_head":
            actor, year = self.portal._study_head(session)
            if member.team_id != "study_prefects" or member.year_start != year:
                raise PermissionError("The selected membership is outside the Study school year.")
            if self.portal._study_scope.selection and authority != "system_administrator":
                raise PermissionError("Use your selected System Administrator authority.")
        else:
            actor = resolve_actor(session, self.portal._guard(), system_admin=True, require_team=False)
        if authority == "team_head" and member.role_code == "head":
            raise PermissionError("Use the handover action for a departing Head.")
        return actor

    def page(self, *, query="", page=1, membership_id=None):
        if type(query) is not str or len(query) > 120 or type(page) is not int or page < 1:
            raise ValueError("Choose a bounded person search and positive page.")
        if membership_id is not None and (type(membership_id) is not str
                or re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", membership_id) is None):
            raise ValueError("Choose a valid membership identifier.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self.portal._study_scope.require_current()
            actor = resolve_actor(session, self.portal._guard(), require_team=False)
            year = None
            if self.portal._study_scope.selection or not actor.global_grant:
                actor, year = self.portal._study_head(session)
            statement = select(TeamMembershipRecord, PersonRecord).join(PersonRecord, PersonRecord.id == TeamMembershipRecord.person_id).where(
                PersonRecord.name_zh.contains(query.strip(), autoescape=True))
            if year is not None:
                statement = statement.where(TeamMembershipRecord.team_id == "study_prefects",
                                            TeamMembershipRecord.year_start == year)
            if membership_id is not None:
                target_name = session.scalar(statement.with_only_columns(PersonRecord.name_zh).where(
                    TeamMembershipRecord.membership_id == membership_id))
                # Match numbers only require peers with this authorized target's name.
                statement = statement.where(PersonRecord.name_zh == target_name)
            visible_class = func.coalesce(func.nullif(func.trim(TeamMembershipRecord.class_name), ""),
                                          func.trim(TeamMembershipRecord.form), "")
            peers = (PersonRecord.name_zh, TeamMembershipRecord.team_id, TeamMembershipRecord.year_start, visible_class)
            choices = statement.with_only_columns(TeamMembershipRecord.membership_id.label("membership_id"),
                func.count().over(partition_by=peers).label("peer_count"),
                func.row_number().over(partition_by=peers, order_by=TeamMembershipRecord.membership_id).label("peer_number"),
            ).subquery()
            ranked = statement.join(choices, choices.c.membership_id == TeamMembershipRecord.membership_id).outerjoin(
                TeamRecord, TeamRecord.id == TeamMembershipRecord.team_id).add_columns(
                    TeamRecord.name, choices.c.peer_count, choices.c.peer_number)
            if membership_id is not None:
                ranked = ranked.where(TeamMembershipRecord.membership_id == membership_id)
            rows = session.execute(ranked.order_by(TeamMembershipRecord.year_start.desc(),
                PersonRecord.name_zh, PersonRecord.id, TeamMembershipRecord.membership_id)
                .offset((page-1)*20).limit(21)).all()
            has_next = len(rows) > 20
            rows = rows[:20]
            cases = {item.membership_id: item for item in session.scalars(select(MembershipDepartureRecord).where(
                MembershipDepartureRecord.membership_id.in_([member.membership_id for member, *_ in rows])))}
            def departure_authority(member):
                # Regular Study departures retain their existing team waiver history.
                if (not self.portal._study_scope.selection and member.team_id == "study_prefects"
                        and member.year_start == actor.membership.year_start and member.role_code != "head"):
                    return "team_head"
                return "system_administrator"

            return {"page": page, "hasNext": has_next, "globalAuthority": actor.global_grant is not None,
                "studyScopeSelected": self.portal._study_scope.selection is not None,
                "headAuthority": bool(not self.portal._study_scope.selection and actor.global_grant),
                "items": [{"membershipId": member.membership_id, "departureAuthority": departure_authority(member),
                "personId": person.id, "name": person.name_zh, "teamId": member.team_id, "teamName": team_name,
                "yearStart": member.year_start, "className": member.class_name, "form": member.form,
                **({"matchCode": f"{number:02d}"} if count > 1 else {}),
                "version": member.membership_version, "startsOn": member.starts_on.isoformat(), "endsBefore": member.ends_before.isoformat(),
                "departureId": cases[member.membership_id].command_id if member.membership_id in cases else None,
                "departureVersion": cases[member.membership_id].version if member.membership_id in cases else None} for member, person, team_name, count, number in rows]}

    def candidates(self, membership_id, publication_id, *, expected_version, publication_version, authority):
        from roster_core.candidate_review import review_candidates
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            member = session.get(TeamMembershipRecord, membership_id)
            if member is None or member.membership_version != expected_version:
                raise WorkflowConflictError("Membership changed; review again.")
            self._actor(session, authority, member)
            if member.team_id != "study_prefects":
                raise ValueError("External team adjustments require their external provider; none is implemented.")
            from roster_core.publication import PublicationId
            value = self.workflow._read_publication(session, PublicationId(publication_id))
            if value.status != "published" or value.version != publication_version or not plan_in_year(value.plan, member.year_start):
                raise WorkflowConflictError("Publication changed; review again.")
            publications = self.workflow._current_publications(session)
            people, leaves, occupied = self.workflow._publication_inputs(session, value.plan, exclude=value.identity, publications=publications)
            history = ranking_history_arguments(value.plan, publications,
                exclude=value.identity, session=session)
            return {cell.key.value: [{"id": person.id, "name": person.name, "className": person.class_name}
                for person in review_candidates(value.plan, cell.key, people=people, leaves=leaves, occupied=occupied,
                                                published=True, **history).eligible
                if person.id != member.person_id] for cell in value.plan.cells if cell.prefect_id == member.person_id}

    def _pending_people(self, session, value, changes, people):
        """Keep another recorded departure's original duties pending, without reassigning them."""
        receiving = {(person, key.duty_date) for key, person in changes.items() if person is not None}
        missing = {(p.id, d.duty_date) for p in people for d in p.dated_availability or ()
            if d.blocker == "membership_not_effective" and d.membership_id is None} - receiving
        pending = {}
        for cell in value.plan.cells:
            pair = (cell.prefect_id, cell.key.duty_date)
            if cell.key not in changes and pair in missing:
                pending.setdefault(pair, set()).add(cell.key)
        if not pending:
            return people

        # Only a confirmed, committed departure for the original membership can
        # preserve a duty. Ordinary inactive memberships remain ineligible.
        originals = {(p.id, d.duty_date): d for p in value.plan.people for d in p.dated_availability or ()}
        memberships = {originals[pair].membership_id for pair in pending if pair in originals}
        retained = {}
        history = {}
        for case, member, command in session.execute(
                select(MembershipDepartureRecord, TeamMembershipRecord, OperationCommandRecord)
                .join(TeamMembershipRecord, TeamMembershipRecord.membership_id == MembershipDepartureRecord.membership_id)
                .join(OperationCommandRecord, OperationCommandRecord.command_id == MembershipDepartureRecord.command_id)
                .where(MembershipDepartureRecord.membership_id.in_(memberships),
                       OperationCommandRecord.status == "committed",
                       OperationCommandRecord.operation_type.in_(("membership_ended", "membership_ended_with_adjustments")))):
            review, receipt = json.loads(case.document), json.loads(command.result_json)
            if (not member.active or member.team_id != "study_prefects" or review["personId"] != member.person_id
                    or review["endsBefore"] != member.ends_before.isoformat() or review["confirmed"] is not True
                    or receipt["terminationCommitted"] is not True or receipt["departureId"] != case.command_id
                    or receipt["membershipId"] != review["membershipId"] or review["membershipId"] != member.membership_id
                    or receipt["terminationDigest"] != digest(review)):
                continue
            affected = {seat(row["seat"]): row["version"] for row in review["affected"]
                if row["scheduleId"] == value.identity.value and row["personId"] == member.person_id}
            for pair, keys in pending.items():
                person, day = pair
                if (person != member.person_id or day < member.ends_before or pair not in originals
                        or originals[pair].membership_id != member.membership_id or not keys <= affected.keys()):
                    continue
                first = min(affected[k] for k in keys)
                for version in range(first, value.version):
                    if version not in history:
                        prior = self.workflow._read_publication(session, value.identity, version)
                        history[version] = {c.key: continuing_duty_fact(prior, c) for c in prior.plan.cells
                                            if c.state == "assigned"} if prior.status == "published" else {}
                # A name correction can update the printed label without moving this duty.
                if first <= value.version and all(
                        history[v].get(c.key) == continuing_duty_fact(value, c)
                        for c in value.plan.cells if c.key in keys for v in range(first, value.version)):
                    retained[pair] = originals[pair]
        result = []
        for p in people:
            facts = tuple(retained.get((p.id, d.duty_date), d) for d in p.dated_availability or ())
            if facts and facts != p.dated_availability:
                p = replace(p, dated_availability=facts,
                    availability_fingerprint=digest([p.availability_fingerprint, [d.payload() for d in facts]]))
            result.append(p)
        return tuple(result)

    def _review(self, session, identity, expected_version, end, authority, *, adjustments=(), waivers=(), departure_id=None, case_version=None):
        member = session.get(TeamMembershipRecord, identity)
        if member is None or type(expected_version) is not int or member.membership_version != expected_version:
            raise WorkflowConflictError("Review the current membership version.")
        actor = self._actor(session, authority, member)
        end = date.fromisoformat(end)
        existing = session.scalar(select(MembershipDepartureRecord).where(MembershipDepartureRecord.membership_id == identity))
        if departure_id:
            if existing is None or existing.command_id != departure_id or existing.version != case_version or member.ends_before != end:
                raise WorkflowConflictError("The recorded departure or follow-up version changed.")
            recorded = session.get(OperationCommandRecord, existing.command_id)
            receipt = json.loads(recorded.result_json) if recorded and recorded.status == "committed" else {}
            if receipt.get("terminationDigest") != digest(json.loads(existing.document)):
                raise WorkflowConflictError("The original termination proof requires recovery review.")
        elif existing or not member.starts_on < end < member.ends_before:
            raise ValueError("Choose an exclusive end date inside this membership; existing departures use follow-up handling.")
        if not departure_id and member.team_id == "study_prefects" and member.role_code == "head":
            from nicegui_app.services.member_directory_guard import preserve_last_head
            day = max(end, member_business_time(session).membership_date)
            if day < member.ends_before:
                preserve_last_head(session, member.person_id, on=day)
        merged = session.get(PersonMergeRecord, member.person_id)
        if merged and merged.active:
            raise WorkflowConflictError("Review canonical identity before changing this membership.")
        person = session.get(PersonRecord, member.person_id)
        current = self.workflow._current_publications(session)
        affected = [{"scheduleId": value.identity.value, "version": value.version, "seat": {"date": cell.key.duty_date.isoformat(),
            "post": cell.key.business.value, "seatIndex": cell.key.seat_index}, "personId": cell.prefect_id,
            **service_display_fields(value.plan, cell.key)}
            for value in current if value.status == "published" and member.team_id == "study_prefects" and plan_in_year(value.plan, member.year_start)
            for cell in value.plan.cells if cell.prefect_id == person.id and cell.key.duty_date >= end]
        affected_keys = {(item["scheduleId"], seat(item["seat"])): item for item in affected}
        changes = {}
        for item in adjustments:
            if type(item) is not dict or set(item) != {"scheduleId", "version", "seat", "personId"}:
                raise ValueError("Each selected adjustment needs an exact version, seat and chosen replacement or vacancy.")
            key = (item["scheduleId"], seat(item["seat"]))
            if key not in affected_keys or item["version"] != affected_keys[key]["version"] or key in changes:
                raise WorkflowConflictError("Only distinct affected assignments can be resolved here.")
            if item["personId"] == person.id:
                raise ValueError("An ended membership cannot be its own replacement.")
            changes[key] = item["personId"]
        selected_rosters = {key[0] for key in changes}
        if any(key[0] in selected_rosters and key not in changes for key in affected_keys):
            raise ValueError("Resolve all affected seats within each selected roster together; other rosters may remain unresolved.")
        pending, obligations = [], []
        if member.team_id == "study_prefects":
            account_ids = list(session.scalars(select(MemberAccountRecord.id).where(MemberAccountRecord.prefect_id == person.id)))
            pending = list(session.scalars(select(MemberExchangeRecord).where(MemberExchangeRecord.status.in_(ACTIVE), exchange_year_scope(member.year_start),
                or_(MemberExchangeRecord.applicant_id.in_(account_ids), MemberExchangeRecord.recipient_id.in_(account_ids))).order_by(MemberExchangeRecord.id)))
            for obligation, first in session.execute(select(ReciprocalObligationRecord, MemberExchangeRecord)
                    .join(MemberExchangeRecord, MemberExchangeRecord.id == ReciprocalObligationRecord.id)
                    .where(ReciprocalObligationRecord.status.in_(OUTSTANDING), obligation_year_scope(member.year_start)).order_by(ReciprocalObligationRecord.id)):
                owners = parties(session, first)
                if person.id in owners["people"]:
                    obligations.append({"id": obligation.id, "version": obligation.version, "status": obligation.status,
                        "currentOwners": owners["people"], "originDigest": digest(json.loads(first.document))})
        selected_waivers = []
        by_id = {item["id"]: item for item in obligations}
        for waiver in waivers:
            if (type(waiver) is not dict or set(waiver) != {"id", "version"} or waiver["id"] not in by_id
                    or waiver["version"] != by_id[waiver["id"]]["version"] or waiver["id"] in selected_waivers):
                raise WorkflowConflictError("Select current, outstanding obligations belonging to this departure.")
            selected_waivers.append(waiver["id"])
        prepared, inputs = [], []
        for value in current:
            if value.identity.value not in selected_rosters:
                continue
            people, leaves, occupied = self.workflow._publication_inputs(session, value.plan, exclude=value.identity, publications=current)
            occupied = tuple(item for item in occupied if not item.assignment or item.assignment.schedule_id not in selected_rosters)
            selected = {key[1]: choice for key, choice in changes.items() if key[0] == value.identity.value}
            people = self._pending_people(session, value, selected, people)
            updated = correct_publication(value, selected,
                reason="Explicit departure adjustment", command_id=publications.child_command("departure-preview", value.identity.value),
                people=people, leaves=leaves, occupied=occupied, retained_weekdays=current_retentions(session, value),
                **ordinary_history_arguments(value.plan, tuple(item for item in current
                    if item.identity.value not in selected_rosters), exclude=value.identity, session=session))
            prepared.append((value, updated))
            inputs.append([value.identity.value, digest(encode_draft(updated.plan))])
        if prepared:
            from roster_core.dated_draft import DutyCommitment
            from nicegui_app.services.custom_workflow import context_dates
            final = {value.identity.value: value for value in current}
            final.update({value.identity.value: value for _, value in prepared})
            occupancy = effective_occupancy(tuple(final.values()))
            refreshed = []
            for old, value in prepared:
                dates = set(context_dates(value.plan.schedule.dates) if value.plan.custom and value.plan.schedule.mode.value == "weekly" else value.plan.schedule.dates)
                occupied = tuple(DutyCommitment.from_occupied(row) for row in occupancy if row.schedule_id != value.identity
                    and row.duty_date in dates and row.person_id in {person.id for person in value.plan.people})
                refreshed.append((old, replace(value, plan=edit_draft(value.plan, {}, occupied=occupied,
                    **ordinary_history_arguments(value.plan, tuple(final.values()), exclude=value.identity, session=session)))))
            prepared = refreshed
        effect = {"membershipId": identity, "membershipVersion": member.membership_version, "personId": person.id,
            "personVersion": person.version, "teamId": member.team_id, "roleCode": member.role_code, "name": person.name_zh,
            "previousEndsBefore": member.ends_before.isoformat(), "endsBefore": end.isoformat(), "authority": authority,
            "actorEvidence": actor.evidence(), "affected": affected, "pendingRequests": [record_data(row) for row in pending],
            "obligations": obligations, "adjustments": list(adjustments), "waivers": list(waivers), "inputs": inputs,
            "departureId": departure_id, "caseVersion": case_version, "blockers": [], "accountsUnchanged": True,
            "externalAdapter": "NOT_IMPLEMENTED", "externalDutiesUnchanged": True}
        return {**effect, "fingerprint": digest(effect)}, member, actor, prepared, pending

    def preview(self, membership_id, *, expected_version, ends_before, authority, adjustments=(), waivers=(), departure_id=None, case_version=None):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._review(session, membership_id, expected_version, ends_before, authority, adjustments=adjustments,
                waivers=waivers, departure_id=departure_id, case_version=case_version)[0]

    def _execute(self, operation, membership_id, *, expected_version, ends_before, authority, fingerprint, confirmed, reason, command_id,
                 adjustments=(), waivers=(), departure_id=None, case_version=None):
        if confirmed is not True or type(reason) is not str:
            raise ValueError("Confirm the effects and provide a valid reason if needed.")
        if not reason.strip():
            reason = ""
        if len(reason) > 2000:
            raise ValueError("Any reason must be at most 2000 characters.")
        def authorize(session):
            self._actor(session, authority, session.get(TeamMembershipRecord, membership_id))

        def action(session):
            review, member, actor, prepared, pending = self._review(session, membership_id, expected_version, ends_before, authority,
                adjustments=adjustments, waivers=waivers, departure_id=departure_id, case_version=case_version)
            if review["fingerprint"] != fingerprint:
                raise WorkflowConflictError("Departure impacts, eligibility, ownership or authority changed. Review again.")
            case_id = departure_id or command_id
            if not departure_id:
                member.ends_before = date.fromisoformat(ends_before)
                member.membership_version += 1
                person = session.get(PersonRecord, member.person_id)
                person.version += 1
                person.updated_at = self.workflow._now()
                case = MembershipDepartureRecord(command_id=case_id, membership_id=membership_id, version=1,
                    document=encoded({**review, "reason": reason, "confirmed": True}))
                session.add(case)
            else:
                case = session.get(MembershipDepartureRecord, case_id)
                if not review["adjustments"] and not review["waivers"]:
                    raise ValueError("Choose at least one remaining duty or return arrangement to resolve.")
                case.version += 1
            prepared = tuple((old, replace(new, command_id=publications.child_command(command_id, new.identity.value))) for old, new in prepared)
            # Exact selected publications are already validated against current
            # inputs. No account, other membership or external source is edited.
            publications.store(self.workflow, session, prepared, parent_command=command_id)
            for request in pending:
                if request.status in ACTIVE:
                    request.needs_recheck = True
            proofs, notified = [], {member.person_id}
            for waiver in waivers:
                obligation = session.get(ReciprocalObligationRecord, waiver["id"])
                first = session.get(MemberExchangeRecord, obligation.id)
                owners = parties(session, first)
                basis = HEAD_BASIS if authority == "team_head" else "system_administrator_override"
                evidence = {"departureId": case_id, "membershipId": membership_id, "teamId": member.team_id,
                    "actorEvidence": actor.evidence(), "currentOwners": owners["people"], "originDigest": digest(json.loads(first.document)),
                    "authorityMembership": {key: getattr(actor.membership, key) for key in
                        ("membership_id", "membership_version", "team_id", "role_code", "active")} if actor.membership else None,
                    "reason": reason, "confirmed": True, "counterpartConsent": False, "reviewFingerprint": fingerprint,
                    "waiverDoesNotCancelDuties": True, "waiverIsNotFulfilment": True}
                for request_id in (obligation.return_request_id, obligation.waiver_request_id):
                    request = session.get(MemberExchangeRecord, request_id) if request_id else None
                    if request and request.status in ACTIVE:
                        finish(session, request, "INVALIDATED", actor_id=actor.account.id, basis=basis, command_id=command_id,
                            now=self.workflow._now(), evidence={"cause": "departure_waiver", "obligationId": obligation.id})
                from nicegui_app.services.member_reversals import related_requests
                for request in session.scalars(related_requests(obligation.id).where(MemberExchangeRecord.status.in_(ACTIVE))):
                    finish(session, request, "INVALIDATED", actor_id=actor.account.id, basis=basis, command_id=command_id,
                        now=self.workflow._now(), evidence={"cause":"departure_waiver", "obligationId":obligation.id})
                transition(session, obligation, "WAIVED", WAIVER_ACTION, actor_id=actor.account.id, basis=basis,
                    command_id=command_id, now=self.workflow._now(), evidence=evidence)
                obligation.waiver_request_id = None
                notified.update(owners["people"])
                proofs.append({"id": obligation.id, "version": obligation.version, "basis": basis, "effectDigest": digest(evidence)})
            notified.update(choice for choice in (item["personId"] for item in adjustments) if choice)
            notified.update(session.scalars(select(MemberAccountRecord.prefect_id).where(MemberAccountRecord.id.in_(
                {identity for request in pending for identity in (request.applicant_id, request.recipient_id)}))))
            day = member_business_time(session).membership_date
            notified.update(session.scalars(select(TeamMembershipRecord.person_id).where(TeamMembershipRecord.team_id == member.team_id,
                TeamMembershipRecord.active.is_(True), TeamMembershipRecord.role_code == "head", TeamMembershipRecord.starts_on <= day,
                TeamMembershipRecord.ends_before > day)))
            for person_id in notified:
                session.add(PersonNoticeRecord(event_id=digest([command_id, operation]), person_id=person_id,
                    kind=operation, command_id=command_id, created_at=self.workflow._now()))
            effect = {"preview": review, "reason": reason, "confirmed": True, "departureId": case_id}
            session.add(PersonCorrectionRecord(command_id=command_id, actor_account_id=actor.account.id, person_id=member.person_id,
                action="membership_departure", evidence=encoded(effect), created_at=self.workflow._now()))
            return {"departureId": case_id, "caseVersion": case.version, "membershipId": membership_id,
                "membershipVersion": member.membership_version, "endsBefore": ends_before, "terminationCommitted": True,
                "terminationDigest": digest(json.loads(case.document)),
                "publications": publications.publication_receipts(prepared), "waivers": proofs, "accountsUnchanged": True,
                "unresolvedAssignmentCount": len(review["affected"])-len(adjustments), "unresolvedObligationCount": len(review["obligations"])-len(waivers),
                "notificationRecorded": True, "counterpartConsent": False, "reviewFingerprint": fingerprint}
        return self.portal._observed_command(operation, command_id, {"membershipId": membership_id, "expectedVersion": expected_version,
            "endsBefore": ends_before, "authority": authority, "fingerprint": fingerprint, "reason": reason, "adjustments": adjustments,
            "waivers": waivers, "departureId": departure_id, "caseVersion": case_version}, action,
            system_admin=authority == "system_administrator" and not self.portal._study_scope.selection,
            study_head=authority == "team_head" or bool(self.portal._study_scope.selection),
            authorize_before_claim=authorize,
            recovery_children=lambda session, receipt: publications.backup_commands(self.workflow, session, receipt, parent_command=command_id))

    def end_membership(self, membership_id, **arguments):
        if arguments.get("adjustments") or arguments.get("waivers") or arguments.get("departure_id"):
            raise ValueError("End-only commits termination and unresolved impacts, not selected changes or waivers.")
        return self._execute("membership_ended", membership_id, **arguments)

    def end_with_adjustments(self, membership_id, **arguments):
        if arguments.get("departure_id"):
            raise ValueError("An existing departure uses its separate follow-up command.")
        return self._execute("membership_ended_with_adjustments", membership_id, **arguments)

    def resolve_impacts(self, membership_id, **arguments):
        if not arguments.get("departure_id"):
            raise ValueError("Choose the already committed departure to handle its remaining impacts.")
        return self._execute("departure_impacts_resolved", membership_id, **arguments)
