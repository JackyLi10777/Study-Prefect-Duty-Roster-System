"""Own permanent changes and explicit Head decisions using the shared command transaction.

Permanent weekdays remain in prefect_availability; ordered committed changes
resolve actual-date eligibility. Pending removals never become solver inputs.
Explicit Head coordination shares the parent command's atomic transaction.
"""
from nicegui_app.services.ordinary_history import ranking_history_arguments
from roster_policy.configurable import parse_business_id
from dataclasses import asdict
import hashlib
import json
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from datetime import date

from sqlalchemy import and_, func, or_, select

from roster_core.command_identity import normalize_command_id
from roster_core.member_availability import AvailabilityDelta, ordered_weekdays
from roster_core.publication import PublicationId, publication_candidate_review
from roster_policy import SchoolDay
from roster_policy.configurable import BusinessId, SeatKey
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.person_notices import record_team_notice
from nicegui_app.services import member_availability_coordination as coordination
from nicegui_app.persistence.models import (
    AvailabilityReductionRecord, PrefectAvailabilityRecord, DatedPersonRecord, PersonRecord, TeamMembershipRecord, OperationCommandRecord,
    PublicationCurrentRecord, PublicationOccupancyRecord,
)
from nicegui_app.services.workflow_types import PrefectInput, WorkflowConflictError
from nicegui_app.services.member_dated_availability import DatedAvailabilityMixin, restriction_release_window
from nicegui_app.services.head_dated_availability import HeadDatedAvailabilityMixin
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.effective_availability import SCHEDULING_CHANGE, scheduling_states


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _reason(value, *, required):
    if type(value) is str:
        note = value.strip()
        if (note or not required) and len(note) <= 1000:
            return note
    raise ValueError("Provide a reason of 1–1000 characters for this decision." if required
                     else "A reason may contain at most 1000 characters.")


def effective_days(session, person_id, *, membership_id=None):
    if membership_id is None:
        from nicegui_app.services.directory_identity import membership_on
        member = membership_on(session, person_id, on=member_business_time(session).membership_date)
        if member is None:
            return ()
        membership_id = member.membership_id
    return ordered_weekdays(session.scalars(select(PrefectAvailabilityRecord.day).where(
        PrefectAvailabilityRecord.membership_id == membership_id)).all())


class MemberAvailability(DatedAvailabilityMixin, HeadDatedAvailabilityMixin):
    def __init__(self, portal):
        self.portal = portal
        self.workflow = portal._workflow

    def _validate_days(self, person, days):
        self.workflow._validate_prefect_input(PrefectInput(name_zh=person.name_zh, form=person.form,
            class_name=person.class_name, role_code=person.role_code, available_days=ordered_weekdays(days),
            fixed_general_duty=person.fixed_general_duty))

    @staticmethod
    def _version(current, expected):
        if type(expected) is not int or current != expected:
            raise WorkflowConflictError("The reviewed availability changed. Reload and reconcile your intended days.")

    def _delta(self, session, person, desired, expected_version):
        from nicegui_app.services.questionnaire_availability import reject_recurring_write
        reject_recurring_write(session, person.membership_id)
        self._version(person.version, expected_version)
        self._validate_days(person, desired)
        return AvailabilityDelta.between(effective_days(session, person.id, membership_id=person.membership_id), desired)

    def preview(self, desired, *, expected_version):
        self.portal._guard()
        desired = ordered_weekdays(desired)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self.portal._account(session)
            delta = self._delta(session, person, desired, expected_version)
            return {**asdict(delta), "version": person.version, "desired": desired,
                "affected": self._affected(session, person.id, delta.removals)}

    def submit(self, desired, *, expected_version, reason, command_id):
        self.portal._guard()
        desired = ordered_weekdays(desired)
        reason = _reason(reason, required=False)
        command_id = normalize_command_id(command_id)
        def action(session):
            account, person = self.portal._account(session)
            delta = self._delta(session, person, desired, expected_version)
            _reason(reason, required=bool(delta.removals))
            request_id = None
            if delta.removals:
                request_id = str(uuid4())
                session.add(AvailabilityReductionRecord(id=request_id, prefect_id=person.id, applicant_id=account.id,
                    reviewed_person_version=person.version, intent=_json({"desired": desired, "membershipId": person.membership_id, **asdict(delta)}),
                    reason=reason, status="pending", version=1, created_at=self.workflow._now(), command_id=command_id))
            if delta.added or delta.removals:
                # Claim the full-form intent even for a removal-only submission.
                # Old browser forms cannot silently duplicate obsolete removal intent.
                self.workflow._replace_availability(session, person.id, delta.effective_while_pending, membership_id=person.membership_id)
                person.version += 1
                person.updated_at = self.workflow._now()
                record_team_notice(session, membership_date=member_business_time(session).membership_date, command_id=command_id, person_ids=(person.id,), team_id=person.team_id,
                    kind="availability_reduction_pending" if request_id else "availability_changed", now=self.workflow._now(),
                    head_kind="availability_review_required" if request_id else "team_availability_changed")
            return {"version": person.version, "effectiveDays": list(delta.effective_while_pending),
                "added": list(delta.added), "pendingRemovals": list(delta.removals), "requestId": request_id,
                "status": "pending_head" if request_id else "saved" if delta.added else "unchanged"}
        return self.portal._observed_command("member_availability_submitted", command_id,
            {"desired": desired, "expectedVersion": expected_version, "reason": reason}, action)

    @staticmethod
    def _output(record):
        intent = json.loads(record.intent)
        return {"id": record.id, "version": record.version, "personId": record.prefect_id,
            "status": record.status, "reason": record.reason, "removals": intent["removals"],
            "added": intent["added"], "createdAt": record.created_at.isoformat(),
            "decision": json.loads(record.decision) if record.decision else None,
            "origin": intent.get("origin", "member_request"), "scope": intent.get("scope"),
            **{name: intent[name] for name in ("postLabel", "postLabelZh") if name in intent}}

    @staticmethod
    def _restriction_states(session, rows):
        from nicegui_app.persistence.models import AvailabilityChangeRecord
        selected = [row for row in rows if row["status"] == "approved" and (row["scope"] or {}).get("restriction")]
        if selected:
            released = set(session.scalars(select(AvailabilityChangeRecord.request_id).where(
                AvailabilityChangeRecord.request_id.in_([row["id"] for row in selected]),
                AvailabilityChangeRecord.allowed.is_(True))))
            clock = member_business_time(session)
            for row in selected:
                row["restrictionState"] = ("released" if row["id"] in released else
                                           restriction_release_window(row["scope"], clock)[0])
        return rows

    def requests(self, *, head=False):
        return self.request_page(head=head, status="pending" if head else "all")["items"]

    @staticmethod
    def _page(session, query, page):
        if type(page) is not int or not 1 <= page <= 2**31 - 1:
            raise ValueError("Choose a positive integer page.")
        total = session.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
        pages = max(1, (total + 19) // 20)
        current = min(page, pages)
        return {"page": current, "pages": pages, "pageSize": 20, "total": total,
            "items": session.execute(query.offset((current - 1) * 20).limit(20)).all()}

    @staticmethod
    def _recurring_membership():
        record = AvailabilityReductionRecord
        # An older self-submission can still prove its appointment through
        # the committed actor evidence; its creation date alone cannot.
        committed_membership = select(func.json_extract(OperationCommandRecord.result_json, "$.actorEvidence.membershipId")).where(
            OperationCommandRecord.command_id == record.command_id,
            OperationCommandRecord.status == "committed",
            func.json_extract(OperationCommandRecord.result_json, "$.actorEvidence.personId") == record.prefect_id
        ).correlate(record).scalar_subquery()
        return func.coalesce(func.json_extract(record.intent, "$.membershipId"), committed_membership)

    @staticmethod
    def _head_request_scope(year):
        record, membership = AvailabilityReductionRecord, TeamMembershipRecord
        start = func.json_extract(record.intent, "$.scope.start")
        end = func.json_extract(record.intent, "$.scope.end")
        member_id = MemberAvailability._recurring_membership()
        permanent = and_(start.is_(None), end.is_(None), member_id == membership.membership_id)
        dated = and_(func.json_extract(record.intent, "$.scope.teamId") == membership.team_id,
                     start >= membership.starts_on, end < membership.ends_before, start <= end)
        return select(membership.membership_id).where(membership.team_id == "study_prefects",
            membership.year_start == year, membership.person_id == record.prefect_id,
            or_(permanent, dated)).correlate(record).exists()

    def _head_request(self, session, request_id):
        actor, year = self.portal._study_head(session)
        record = session.scalar(select(AvailabilityReductionRecord).where(
            AvailabilityReductionRecord.id == request_id, self._head_request_scope(year)))
        if record is None:
            raise PermissionError("This request is outside the selected Study school year.")
        return actor.account, record

    def head_request(self, request_id):
        self.portal._guard()
        if type(request_id) is not str or len(request_id) != 36 or str(UUID(request_id)) != request_id:
            raise ValueError("Choose a valid availability request ID.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, record = self._head_request(session, request_id)
            person = session.get(PersonRecord, record.prefect_id)
            if person is None:
                raise WorkflowConflictError("The request has no current person record.")
            return self._restriction_states(session, [{**self._output(record), "name": person.name_zh}])[0]

    def request_page(self, *, page=1, head=False, status="all"):
        self.portal._guard()
        if type(status) is not str or status not in {"all", "pending", "approved", "rejected", "withdrawn"}:
            raise ValueError("Unknown request status filter.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            query = select(AvailabilityReductionRecord, PersonRecord.name_zh).join(
                PersonRecord, PersonRecord.id == AvailabilityReductionRecord.prefect_id)
            if head:
                _, year = self.portal._study_head(session)
                query = query.where(self._head_request_scope(year))
            else:
                _, person = self.portal._account(session)
                query = query.where(AvailabilityReductionRecord.prefect_id == person.id)
            if status != "all":
                query = query.where(AvailabilityReductionRecord.status == status)
            result = self._page(session, query.order_by(AvailabilityReductionRecord.created_at.desc(), AvailabilityReductionRecord.id), page)
            result["items"] = self._restriction_states(session, tuple(
                {**self._output(record), **({"name": name} if head else {})} for record, name in result["items"]))
            if not head and result["total"]:
                # A pending weekly change can be older than the first page of history.
                record = AvailabilityReductionRecord
                pending = session.scalars(select(record.intent).where(
                    record.prefect_id == person.id, record.status == "pending",
                    func.json_extract(record.intent, "$.scope").is_(None),
                    self._recurring_membership() == person.membership_id))
                submitted = {day for intent in pending for day in json.loads(intent)["removals"]}
                if submitted:
                    result["pendingWeekdays"] = ordered_weekdays(submitted)
            return result

    def head_pending_count(self, session, year):
        return session.scalar(select(func.count()).select_from(AvailabilityReductionRecord).join(
            PersonRecord, PersonRecord.id == AvailabilityReductionRecord.prefect_id).where(
            self._head_request_scope(year), AvailabilityReductionRecord.status == "pending"))

    @staticmethod
    def _directory(session, year):
        person = DatedPersonRecord
        today = member_business_time(session).membership_date
        # Keep the same marker for indistinguishable classmates across searches,
        # pages, the individual editor and the final batch review.
        peers = (person.name_zh, person.class_name)
        return select(person.id, person.name_zh, person.class_name, person.membership_id,
            func.count().over(partition_by=peers).label("peer_count"),
            func.row_number().over(partition_by=peers, order_by=person.id).label("peer_number")).where(
                person.active.is_(True), person.team_id == "study_prefects", person.year_start == year,
                person.starts_on <= today, person.ends_before > today).subquery()

    def _name_markers(self, session, year, identities):
        people = self._directory(session, year)
        pairs = session.execute(select(people.c.id, people.c.peer_number).where(
            people.c.peer_count > 1, people.c.id.in_(identities)))
        return {identity: f"{number:02d}" for identity, number in pairs}

    def head_people(self, *, query="", page=1, paused_only=False):
        self.portal._guard()
        if type(query) is not str or len(query) > 100:
            raise ValueError("Search using at most 100 characters.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, year = self.portal._study_head(session)
            directory = self._directory(session, year)
            statement = select(directory)
            if query.strip():
                statement = statement.where(or_(directory.c.name_zh.contains(query.strip(), autoescape=True),
                    directory.c.class_name.contains(query.strip(), autoescape=True)))
            if paused_only:
                states = scheduling_states(session, session.scalars(
                    statement.with_only_columns(directory.c.membership_id)))
                paused = [key for key, state in states.items() if state["paused"]]
                statement = statement.where(directory.c.membership_id.in_(paused))
            result = self._page(session, statement.order_by(directory.c.name_zh, directory.c.id), page)
            if not paused_only:
                states = scheduling_states(session, (row.membership_id for row in result["items"]))
            result["items"] = tuple({"id": row.id, "name": row.name_zh, "className": row.class_name,
                "scheduling": states[row.membership_id],
                **({"matchCode": f"{row.peer_number:02d}"} if row.peer_count > 1 else {})}
                for row in result["items"])
            return result

    def _head_targets(self, session, identities):
        actor, year = self.portal._study_head(session)
        today = member_business_time(session).membership_date
        rows = session.scalars(select(DatedPersonRecord).where(DatedPersonRecord.id.in_(identities),
            DatedPersonRecord.team_id == "study_prefects",
            DatedPersonRecord.starts_on <= today, DatedPersonRecord.ends_before > today)).all()
        people = {p.id: p for p in rows}
        if len(people) != len(rows):
            raise WorkflowConflictError("Overlapping memberships require identity correction.")
        if len(people) != len(identities) or any(not p.active or p.year_start != year for p in rows):
            raise WorkflowConflictError("Select a current active directory entry in the selected school year.")
        return actor.account, {key: people[key] for key in identities}

    def _head_target(self, session, person_id):
        if type(person_id) is not str:
            raise WorkflowConflictError("Select a current active directory entry in the selected school year.")
        account, people = self._head_targets(session, (person_id,))
        return account, people[person_id]

    def head_person(self, person_id):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self._head_target(session, person_id)
            from nicegui_app.services.questionnaire_availability import scheduling_status
            questionnaire = scheduling_status(session, person.membership_id)
            markers = self._name_markers(session, person.year_start, [person.id])
            return {"id": person.id, "name": person.name_zh, "days": effective_days(session, person.id), "version": person.version,
                "scheduling": scheduling_states(session, [person.membership_id])[person.membership_id],
                **({"matchCode": markers[person.id], "className": person.class_name} if markers else {}),
                **({'questionnaire': questionnaire} if questionnaire['managed'] else {})}

    def set_scheduling_paused(self, person_id, *, membership_id, expected_revision, paused, command_id):
        """Change new scheduling only. Leave account access, availability and issued duties intact."""
        if type(paused) is not bool or type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("Choose a scheduling state and its current revision.")

        def authorize(session):
            _, person = self._head_target(session, person_id)
            if person.membership_id != membership_id:
                raise WorkflowConflictError("Review the current school-year membership before saving.")

        def action(session):
            current = scheduling_states(session, [membership_id])[membership_id]
            if current["revision"] != expected_revision or current["paused"] == paused:
                raise WorkflowConflictError("Scheduling changed. Review this prefect again.")
            from nicegui_app.persistence.member_exchanges import mark_recheck_people
            mark_recheck_people(session, (person_id,))
            return dict(operation=SCHEDULING_CHANGE, personId=person_id, scheduling=dict(
                membershipId=membership_id, paused=paused, revision=expected_revision + 1))

        return self.portal._observed_command(SCHEDULING_CHANGE, command_id,
            dict(personId=person_id, membershipId=membership_id, expectedRevision=expected_revision, paused=paused),
            action, study_head=True, authorize_before_claim=authorize)

    @staticmethod
    def _scope_impacts(session, preview, year):
        identities = {seat["scheduleId"] for seat in preview["affected"]}
        if identities:
            from nicegui_app.services.study_exception_scope import duty_sources_in_year
            _, publications = duty_sources_in_year(year)
            selected = publications.subquery()
            available = session.scalars(select(selected.c.schedule_id).where(selected.c.schedule_id.in_(identities)))
            if identities != set(available):
                raise PermissionError("An affected published duty belongs to another Study school year.")
        return preview

    def _maintenance_preview(self, session, person, desired, expected_version):
        delta = self._delta(session, person, desired, expected_version)
        evidence = {"personId": person.id, "name": person.name_zh, "personVersion": person.version,
            "current": list(effective_days(session, person.id)), "after": list(desired), **asdict(delta),
            "affected": self._affected(session, person.id, delta.removals), "basis": "head_maintenance"}
        self._scope_impacts(session, evidence, person.year_start)
        return {**evidence, "fingerprint": hashlib.sha256(_json(evidence).encode("utf-8")).hexdigest()}

    def preview_maintenance(self, person_id, desired, *, expected_version):
        self.portal._guard()
        desired = ordered_weekdays(desired)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self._head_target(session, person_id)
            return self._maintenance_preview(session, person, desired, expected_version)

    @staticmethod
    def _maintenance_decision_id(command_id):
        # Stable for read-only preview and retry; this does not create or reserve
        # a member request. The command owner binds identity and complete intent.
        return str(uuid5(NAMESPACE_URL, "service-weave:head-maintenance:" + normalize_command_id(command_id)))

    def maintenance_candidates(self, person_id, desired, assignment, *, expected_version):
        self.portal._guard()
        desired = ordered_weekdays(desired)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self._head_target(session, person_id)
            preview = self._maintenance_preview(session, person, desired, expected_version)
            return self._resolution_candidates(session, person, preview, assignment)

    def maintenance_coordination_preview(self, person_id, desired, resolutions, *, expected_version, command_id):
        self.portal._guard()
        desired = ordered_weekdays(desired)
        resolutions = coordination.normalize_resolutions(resolutions)
        decision_id = self._maintenance_decision_id(command_id)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self._head_target(session, person_id)
            preview = self._maintenance_preview(session, person, desired, expected_version)
            result, _ = coordination.prepare(self.workflow, session, person, preview, resolutions,
                decision_id=decision_id, command_id=command_id)
            return result

    def maintain(self, person_id, desired, *, expected_version, reason, published_action, preview_fingerprint, command_id, resolutions=None):
        self.portal._guard()
        desired = ordered_weekdays(desired)
        reason = _reason(reason, required=False)
        command_id = normalize_command_id(command_id)
        if published_action not in {"KEEP_EXISTING", "COORDINATE"}:
            raise WorkflowConflictError("Explicitly retain duties or review coordinated corrections.")
        coordinate = published_action == "COORDINATE"
        if coordinate and resolutions is None:
            raise WorkflowConflictError("Choose an action for every affected assignment.")
        if not coordinate and resolutions is not None:
            raise ValueError("Only explicit coordination may carry publication changes.")
        resolutions = coordination.normalize_resolutions(resolutions) if coordinate else None
        prepared = ()
        def action(session):
            nonlocal prepared
            account, person = self._head_target(session, person_id)
            preview = self._maintenance_preview(session, person, desired, expected_version)
            decision_id = self._maintenance_decision_id(command_id)
            basis = "head_direct_maintenance" if account.prefect_id == person.id else "head_maintenance"
            reviewed = preview
            if coordinate:
                reviewed, prepared = coordination.prepare(self.workflow, session, person, preview, resolutions,
                    decision_id=decision_id, command_id=command_id)
            if reviewed["fingerprint"] != preview_fingerprint:
                raise WorkflowConflictError("The directory or affected publication changed; review the current preview.")
            request_id = None
            if preview["added"] or preview["removals"]:
                # Additions and the reviewed reduction share ONE commit/version.
                self.workflow._replace_availability(session, person.id, preview["effective_while_pending"], membership_id=person.membership_id)
                if preview["removals"]:
                    request_id = decision_id
                    now = self.workflow._now()
                    session.add(AvailabilityReductionRecord(id=request_id, prefect_id=person.id, applicant_id=account.id,
                        reviewed_person_version=person.version, intent=_json({"origin": "head_maintenance", "desired": desired, "membershipId": person.membership_id,
                            "added": preview["added"], "removals": preview["removals"],
                            "effective_while_pending": preview["effective_while_pending"]}),
                        reason=reason, status="approved", version=1, created_at=now, command_id=command_id,
                        decided_at=now, decision_actor_id=account.id, decision_command_id=command_id,
                        decision=_json({"basis": basis, "reason": reason,
                            "publishedAction": published_action, "preview": preview,
                            **({"resolutions": resolutions, "coordination": reviewed} if coordinate else {})})))
                    session.flush()
                    self.workflow._replace_availability(session, person.id, desired, reduction_id=request_id, membership_id=person.membership_id)
                person.version += 1
                person.updated_at = self.workflow._now()
            if coordinate:
                # The read-only preview used hypothetical eligibility. Child
                # snapshots must freeze the real, newly committed-order inputs.
                _, prepared = coordination.prepare(self.workflow, session, person, preview, resolutions,
                    decision_id=decision_id, command_id=command_id)
            if preview["added"] or preview["removals"]:
                record_team_notice(session, membership_date=member_business_time(session).membership_date, command_id=command_id, person_ids=(person.id,), team_id=person.team_id,
                    kind="availability_changed", head_kind="team_availability_changed", now=self.workflow._now())
            return {"basis": basis, "status": "saved" if preview["added"] or preview["removals"] else "unchanged",
                "personId": person.id, "version": person.version, "effectiveDays": list(desired),
                "requestId": request_id, "publishedAction": published_action, "reason": reason,
                "review": reviewed,
                **({"publications": coordination.publication_receipts(prepared),
                    "authority": "head_availability_coordination"} if coordinate else {})}
        return self.portal._observed_command("head_availability_maintained", command_id,
            {"personId": person_id, "desired": desired, "expectedVersion": expected_version, "reason": reason,
                "publishedAction": published_action, "previewFingerprint": preview_fingerprint,
                **({"resolutions": resolutions} if coordinate else {})}, action, study_head=True,
            authorize_before_claim=lambda session: self._head_target(session, person_id),
            after_recorded=(lambda session, receipt: coordination.store(self.workflow, session, prepared, parent_command=command_id)) if coordinate else None,
            recovery_children=(lambda session, receipt: coordination.backup_commands(self.workflow, session, receipt, parent_command=command_id)) if coordinate else None)

    def _request(self, session, request_id, expected_version, *, head):
        if head:
            account, record = self._head_request(session, request_id)
            _, target = self._head_target(session, record.prefect_id)
        else:
            account, person = self.portal._account(session)
            record = session.get(AvailabilityReductionRecord, request_id) if type(request_id) is str else None
            if record is None or record.prefect_id != person.id:
                raise PermissionError("This request is unavailable to this identity.")
        self._version(record.version, expected_version)
        if record.status != "pending":
            raise WorkflowConflictError("This request already has a terminal decision.")
        if not head:
            from nicegui_app.services.directory_identity import membership_on
            target = membership_on(session, record.prefect_id, on=member_business_time(session).membership_date)
            if target is None or not target.active:
                raise WorkflowConflictError("The target directory entry is no longer active.")
        intent = json.loads(record.intent)
        if intent.get("membershipId", target.membership_id) != target.membership_id and not intent.get("scope"):
            raise WorkflowConflictError("This permanent request belongs to an earlier membership; submit a new year-specific request.")
        return account, target, record

    @staticmethod
    def _affected(session, person_id, removals, *, scope=None):
        return MemberAvailability._affected_by_person(session, (person_id,), removals, scope=scope)[person_id]

    @staticmethod
    def _affected_by_person(session, identities, removals, *, scope):
        # Include all retained effective publications in the applicable period.
        from nicegui_app.services.member_dated_availability import DAY_CODES
        from nicegui_app.services.directory_identity import membership_on
        result = {identity: [] for identity in identities}
        days = {DAY_CODES.index(day) for day in removals}
        if not days:
            return result
        if scope is None:
            today = member_business_time(session).membership_date
            members = {key: membership_on(session, key, on=today) for key in identities}
        query = select(PublicationOccupancyRecord).join(PublicationCurrentRecord,
            (PublicationCurrentRecord.schedule_id == PublicationOccupancyRecord.schedule_id)
            & (PublicationCurrentRecord.version == PublicationOccupancyRecord.version)).where(
                PublicationOccupancyRecord.person_id.in_(tuple(result)),
                PublicationOccupancyRecord.mode == (scope["ruleProfile"] if scope else "weekly"))
        if scope is not None:
            query = query.where(PublicationOccupancyRecord.duty_date.between(
                date.fromisoformat(scope["start"]), date.fromisoformat(scope["end"])))
        rows = session.scalars(query.order_by(PublicationOccupancyRecord.duty_date,
                                               PublicationOccupancyRecord.schedule_id)).all()
        from roster_core.effective_availability import DutyRestriction
        restriction = None
        if scope and scope.get("activity"):
            restriction = DutyRestriction.school_activity(scope["activity"])
        elif scope and scope.get("restriction"):
            restriction = DutyRestriction("impact", **scope["restriction"])
        from nicegui_app.persistence.models import PublicationRevisionRecord
        from nicegui_app.services.dated_document import service_display_fields
        from roster_core.publication import decode_publication
        from roster_policy.configurable import CustomBusinessId
        sources = {}
        for row in rows:
            if row.duty_date.weekday() not in days:
                continue
            if scope is None:
                member = members[row.person_id]
                if not member or not member.starts_on <= row.duty_date < member.ends_before:
                    continue
            if restriction and not restriction.overlaps(row.business, row.start_minute, row.end_minute):
                continue
            item = {"scheduleId": row.schedule_id, "version": row.version, "date": row.duty_date.isoformat(),
                    "post": row.business, "seatIndex": row.seat_index}
            if restriction:
                item["serviceTime"] = (f"{row.start_minute//60:02d}:{row.start_minute%60:02d}–"
                                       f"{row.end_minute//60:02d}:{row.end_minute%60:02d}")
            business = parse_business_id(item['post'])
            if isinstance(business, CustomBusinessId):
                source = (item['scheduleId'], item['version'])
                if source not in sources:
                    sources[source] = decode_publication(session.get(PublicationRevisionRecord, source).document)
                item.update(service_display_fields(sources[source].plan,
                    SeatKey(row.duty_date, business, row.seat_index)))
            result[row.person_id].append(item)
        return result

    def _decision_preview(self, session, person, record):
        intent = json.loads(record.intent)
        if intent.get("scope"):
            preview = self._dated_decision_preview(session, person, record, intent["scope"])
            return self._scope_impacts(session, preview, person.year_start)
        removals = intent["removals"]
        current = effective_days(session, person.id)
        after = AvailabilityDelta.approved(current, removals)
        evidence = {"requestId": record.id, "requestVersion": record.version, "personVersion": person.version,
            "current": list(current), "after": list(after), "removals": removals,
            "affected": self._affected(session, person.id, removals)}
        self._scope_impacts(session, evidence, person.year_start)
        # Include temporary input ordering even when the permanent bit is unchanged.
        from nicegui_app.persistence.models import AvailabilityChangeRecord
        evidence["availabilityRevision"] = session.scalar(select(func.max(AvailabilityChangeRecord.sequence)).where(
            AvailabilityChangeRecord.person_id == person.id)) or 0
        return {**evidence, "fingerprint": hashlib.sha256(_json(evidence).encode("utf-8")).hexdigest()}

    def decision_preview(self, request_id, *, expected_version):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person, record = self._request(session, request_id, expected_version, head=True)
            return self._decision_preview(session, person, record)

    def resolution_candidates(self, request_id, assignment, *, expected_version):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person, record = self._request(session, request_id, expected_version, head=True)
            preview = self._decision_preview(session, person, record)
            return self._resolution_candidates(session, person, preview, assignment)

    def _resolution_candidates(self, session, person, preview, assignment):
        normalized = coordination.normalize_resolutions(({**assignment, "action": "keep", "replacementId": None},))[0]
        if assignment not in preview["affected"]:
            raise WorkflowConflictError("Choose an affected assignment from the current preview.")
        current = self.workflow._read_publication(session, PublicationId(normalized["scheduleId"]))
        publications = self.workflow._current_publications(session)
        people, leaves, occupied = self.workflow._publication_inputs(session, current.plan, exclude=current.identity, publications=publications)
        retained = current_retentions(session, current)
        seat = SeatKey(date.fromisoformat(normalized["date"]), parse_business_id(normalized["post"]), normalized["seatIndex"])
        result = publication_candidate_review(current, seat, people=people, leaves=leaves, occupied=occupied, retained_weekdays=retained,
            **ranking_history_arguments(current.plan, publications,
                                        exclude=current.identity, seat=seat, session=session))
        return {"eligible": tuple({"id": item.id, "name": item.name} for item in result.eligible if item.id != person.id),
            "excluded": tuple({"id": item.person.id, "name": item.person.name, "reasons": item.reasons} for item in result.excluded),
            "version": current.version}

    def coordination_preview(self, request_id, resolutions, *, expected_version):
        self.portal._guard()
        resolutions = coordination.normalize_resolutions(resolutions)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person, record = self._request(session, request_id, expected_version, head=True)
            preview = self._decision_preview(session, person, record)
            self._validate_days(person, preview["after"])
            result, _ = coordination.prepare(self.workflow, session, person, preview, resolutions,
                decision_id=record.id, command_id="availability-preview")
            return result

    def decide(self, request_id, *, expected_version, approve, reason, published_action, preview_fingerprint, command_id, resolutions=None):
        self.portal._guard()
        if type(approve) is not bool:
            raise ValueError("Select an explicit approve or reject decision.")
        reason = _reason(reason, required=False)
        command_id = normalize_command_id(command_id)
        if approve and published_action not in {"KEEP_EXISTING", "COORDINATE"}:
            raise WorkflowConflictError("Coordinated decisions need an explicit reviewed resolution or retain choice.")
        coordinate = approve and published_action == "COORDINATE"
        if coordinate and resolutions is None:
            raise WorkflowConflictError("Coordinated decisions require a reviewed action for every affected assignment.")
        if not coordinate and resolutions is not None:
            raise ValueError("Only explicit coordination may carry publication changes.")
        resolutions = coordination.normalize_resolutions(resolutions) if coordinate else None
        if not approve and published_action is not None:
            raise ValueError("Rejection cannot change published duties.")
        prepared = ()
        def action(session):
            nonlocal prepared
            account, person, record = self._request(session, request_id, expected_version, head=True)
            preview = self._decision_preview(session, person, record)
            reviewed = preview
            if coordinate:
                reviewed, prepared = coordination.prepare(self.workflow, session, person, preview, resolutions,
                    decision_id=record.id, command_id=command_id)
            if preview_fingerprint != reviewed["fingerprint"]:
                raise WorkflowConflictError("The availability or affected published duties changed. Review the new preview.")
            if approve and not preview.get("scope"):
                from nicegui_app.services.questionnaire_availability import reject_recurring_write
                reject_recurring_write(session, person.membership_id)
                self._validate_days(person, preview["after"])
            record.status = "approved" if approve else "rejected"
            record.version += 1
            record.decided_at = self.workflow._now()
            record.decision_actor_id = account.id
            record.decision_command_id = command_id
            record.decision = _json({"reason": reason, "publishedAction": published_action,
                "basis": "head_direct_review" if account.prefect_id == record.prefect_id else "head_review", "preview": preview,
                **({"resolutions": resolutions, "coordination": reviewed} if coordinate else {})})
            session.flush()
            if approve:
                if preview.get("scope"):
                    self._apply_dated_reduction(session, person, record, preview["scope"])
                else:
                    self.workflow._replace_availability(session, person.id, preview["after"], reduction_id=record.id,
                        touched_days=preview["removals"], membership_id=person.membership_id)
                person.version += 1
                person.updated_at = self.workflow._now()
            if coordinate:
                _, prepared = coordination.prepare(self.workflow, session, person, preview, resolutions,
                    decision_id=record.id, command_id=command_id)
            record_team_notice(session, membership_date=member_business_time(session).membership_date, command_id=command_id, person_ids=(person.id,), team_id=person.team_id,
                kind="availability_reduction_"+record.status, head_kind="team_availability_changed", now=self.workflow._now())
            return {"requestId": record.id, "requestVersion": record.version, "status": record.status,
                "effectiveDays": preview["after"] if approve else preview["current"], "version": person.version,
                "publishedAction": published_action,
                **({"publications": coordination.publication_receipts(prepared),
                    "authority": "head_availability_coordination"} if coordinate else {})}
        return self.portal._observed_command("availability_reduction_decided", command_id,
            {"requestId": request_id, "expectedVersion": expected_version, "approve": approve,
                "reason": reason, "publishedAction": published_action, "previewFingerprint": preview_fingerprint,
                **({"resolutions": resolutions} if coordinate else {})}, action, study_head=True,
            authorize_before_claim=lambda session: self._head_request(session, request_id),
            after_recorded=(lambda session, receipt: coordination.store(self.workflow, session, prepared, parent_command=command_id)) if coordinate else None,
            recovery_children=(lambda session, receipt: coordination.backup_commands(self.workflow, session, receipt, parent_command=command_id)) if coordinate else None)

    def withdraw(self, request_id, *, expected_version, command_id):
        self.portal._guard()
        command_id = normalize_command_id(command_id)
        def action(session):
            account, person, record = self._request(session, request_id, expected_version, head=False)
            record.status = "withdrawn"
            record.version += 1
            record.decided_at = self.workflow._now()
            record.decision_actor_id = account.id
            record.decision_command_id = command_id
            record.decision = _json({"basis": "applicant_withdrawal"})
            record_team_notice(session, membership_date=member_business_time(session).membership_date, command_id=command_id, person_ids=(person.id,), team_id=person.team_id,
                kind="availability_reduction_withdrawn", head_kind="team_availability_changed", now=self.workflow._now())
            return {"requestId": record.id, "requestVersion": record.version, "status": record.status,
                "effectiveDays": list(effective_days(session, person.id)), "version": person.version}
        return self.portal._observed_command("availability_reduction_withdrawn", command_id,
            {"requestId": request_id, "expectedVersion": expected_version}, action)
