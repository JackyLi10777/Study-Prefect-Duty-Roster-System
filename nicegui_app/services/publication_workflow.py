"""Official publication commands using the existing transaction/recovery owner."""
from datetime import timedelta
import hashlib
import logging
from pathlib import Path

from sqlalchemy import bindparam, delete, select, text, tuple_

from roster_core.command_identity import normalize_command_id
from roster_core.dated_draft import DutyCommitment
from roster_core.schedule_draft import draft_kind
from roster_core.cp_draft import CpDraft
from roster_core.policy_settings import PolicySettings, PolicyVersionConflict
from roster_core.service_minutes import scheduled_service_minutes
from roster_policy.policy_codec import encode_weekly_policy
from roster_core.publication import (
    DraftSource, PublicationError, PublicationId, correct_publication, decode_publication,
    decode_publication_and_source,
    effective_occupancy, encode_publication, ordinary_contributions, publication_candidate_review, publish_draft,
    RebuildSource, republish_draft, restore_slot, validate_transition, withdraw_publication,
)
from nicegui_app.persistence.models import (
    BackupObligationRecord, OperationCommandRecord, PublicationCurrentRecord,
    PublicationOccupancyRecord, PublicationRevisionRecord, PublicationSeriesRecord, PublicationRebuildRecord,
)
from nicegui_app.persistence.member_retention import current_retentions, validate_stored_retentions
from nicegui_app.persistence.member_weekday_consent import validate_stored_weekday_consents
from nicegui_app.persistence.draft_return_proofs import validate_stored_draft_returns
from nicegui_app.persistence.occupancy_proofs import INITIAL_PUBLICATION_AUDIT_KEY, initial_publication_fingerprint
from nicegui_app.services.dated_draft_types import draft_identity, draft_version, edit_payload
from nicegui_app.services.maintenance import MaintenanceModeError
from nicegui_app.services.operation_context import current_operation_actor, head_roster_scope
from nicegui_app.services.transaction_policy_repository import TransactionPolicyRepository
from nicegui_app.services.publication_types import (
    OpenSeatReview, PublicationCommandResult, approval_payload, people_with_totals,
    publication_identity, record_approvals,
)
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError, WorkflowMaintenanceError
from nicegui_app.services.ordinary_history import (
    PublishedDuties, ordinary_history_arguments, ordinary_totals, ranking_history_arguments,
)

_LOGGER = logging.getLogger(__name__)
_OPERATIONS = {"publication_published", "publication_corrected", "publication_restored", "publication_withdrawn", "publication_republished"}


def _vacancy_announced(session, plan):
    from roster_core.publication_notice import announces_to_team
    from nicegui_app.services.member_authorization import member_business_time

    policy = member_business_time(session).policy
    return announces_to_team("roster_revised", draft_kind(plan), has_affected=False,
                             notify_non_assignment_revisions=policy.roster_notify_non_assignment_revisions)


def _paused_duties(session, draft, transfers):
    """Check the proposed recipients, including any agreed return cover."""
    from nicegui_app.persistence.models import TeamMembershipRecord
    from nicegui_app.services.effective_availability import STUDY_TEAM, scheduling_states

    changes = {item.seat: item.to_person for item in transfers}
    proposed = {cell.key: changes.get(cell.key, cell.prefect_id)
                for cell in draft.cells if cell.state == "assigned"}
    members = session.scalars(select(TeamMembershipRecord).where(
        TeamMembershipRecord.team_id == STUDY_TEAM, TeamMembershipRecord.year_start == draft.policy_ref.year_start,
        TeamMembershipRecord.active.is_(True), TeamMembershipRecord.person_id.in_(set(proposed.values())))).all()
    states = scheduling_states(session, (row.membership_id for row in members))
    paused = {row.person_id: row for row in members if states[row.membership_id]["paused"]}
    names = {person.id: person.name for person in draft.people}
    return [{"rules": ["scheduling_paused"], "seat": [key.duty_date.isoformat(), key.business.value, key.seat_index],
             "name": names.get(person, "")} for key, person in proposed.items()
            if person in paused and paused[person].starts_on <= key.duty_date < paused[person].ends_before]


class PublicationWorkflowMixin:
    def publication_candidates(self, identity, seat):
        return self.publication_candidate_review(identity, seat).eligible

    def publication_candidate_review(self, identity, seat, *, expected_version=None):
        self._require_policy_actor()
        publication_identity(identity)
        edit_payload({seat: None})
        if expected_version is not None:
            draft_version(expected_version)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            current = self._read_publication(session, identity)
            if expected_version is not None and current.version != expected_version:
                raise WorkflowConflictError("Publication changed; reload before choosing a replacement.")
            publications = self._current_publications(session)
            people, leaves, occupied, duties = self._publication_context(
                session, current.plan, exclude=identity, publications=publications)
            retained = current_retentions(session, current)
            history_args = ranking_history_arguments(current.plan, publications, exclude=identity, seat=seat,
                                                     session=session, duties=duties)
        return publication_candidate_review(current, seat, people=people, leaves=leaves, occupied=occupied, retained_weekdays=retained, **history_args)

    def _published_open_seat(self, current, seat, *, reopen):
        from datetime import datetime, time, timezone
        from zoneinfo import ZoneInfo
        from roster_policy.configurable import row_for_seat

        cell = next((cell for cell in current.plan.cells if cell.key == seat), None)
        if (current.status != "published" or cell is None or seat in current.plan.locks
                or (reopen and cell.state not in {"business_closed", "unavailable"})
                or (not reopen and (cell.state != "vacant" or seat not in current.plan.exceptions.reopened))):
            raise WorkflowConflictError("Review a currently closed or reopened vacant seat.")
        row = row_for_seat(current.plan.schedule, seat)
        start = datetime.combine(seat.duty_date, time.fromisoformat(row.service.start), ZoneInfo("Asia/Hong_Kong"))
        deadline = start.astimezone(timezone.utc).replace(tzinfo=None)
        self._require_before_seat_start(deadline)
        return deadline

    def _require_before_seat_start(self, deadline):
        from .publication_transfer import require_head_registration_before_start

        require_head_registration_before_start(self, deadline)

    def published_open_seat_review(self, identity, seat, *, expected_version, reopen):
        publication_identity(identity)
        edit_payload({seat: None})
        draft_version(expected_version)
        if type(reopen) is not bool:
            raise WorkflowError("Select the expected seat state.")
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            current = self._read_publication(session, identity)
            if current.version != expected_version:
                raise WorkflowConflictError("The publication changed; review its current version.")
            self._published_open_seat(current, seat, reopen=reopen)
            notify_team = _vacancy_announced(session, current.plan)
            notify_head = session.info.get("study_work_admin_year") is not None
            publications = self._current_publications(session)
            people, leaves, occupied, duties = self._publication_context(
                session, current.plan, exclude=identity, publications=publications)
            retained = current_retentions(session, current)
            history_args = ranking_history_arguments(current.plan, publications, exclude=identity, seat=seat,
                                                     session=session, duties=duties)
        review = publication_candidate_review(current, seat, people=people, leaves=leaves,
            occupied=occupied, retained_weekdays=retained, reopen=reopen, **history_args)
        return OpenSeatReview(review.eligible, review.excluded, review.ranking_evidence,
                              notify_team_if_vacant=notify_team, notify_head=notify_head)

    def publication_transfer_review(self, identity, source, target, *, expected_version):
        from nicegui_app.services.publication_transfer import review_transfer
        self._require_policy_actor()
        publication_identity(identity)
        draft_version(expected_version)
        edit_payload({source: None, target: None})
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            current = self._read_publication(session, identity)
            if current.version != expected_version:
                raise WorkflowConflictError("Publication changed; review the current version before moving people.")
            people, leaves, occupied, history_args = self._correction_inputs(session, current)
            retained = current_retentions(session, current)
        return review_transfer(current, source, target, people=people, leaves=leaves, occupied=occupied, retained_weekdays=retained, **history_args)

    def publication_snapshot(self, identity: PublicationId, *, version=None):
        self._require_policy_actor()
        publication_identity(identity)
        if version is not None:
            draft_version(version)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            return self._read_publication(session, identity, version)

    def _read_publication(self, session, identity, version=None, *, documents=None):
        publication_identity(identity)
        if version is not None:
            draft_version(version)
        values = self._read_publication_rows(session, identity=identity, version=version, documents=documents)
        if len(values) != 1:
            raise WorkflowError("Publication series or revision was not found.")
        return values[0]

    def _read_publication_rows(self, session, *, identity=None, identities=None, version=None, documents=None):
        """One bounded join over requested/current versions, not an N+1 history walk.

        Full historical integrity belongs to startup, backup and restore. Normal
        reads still verify the selected source, command, predecessor and proof.
        """
        query = """
            SELECT s.schedule_id,s.source_draft_id,r.version,r.document,r.command_id,
                   r.source_draft_id AS revision_draft,r.source_draft_version,
                   d.document AS draft_document,d.year_start,d.policy_revision,d.week_start,d.mode,d.weekly_policy_revision,
                   policy.document AS policy_document,c.operation_type,c.status AS command_status,
                   previous.document AS previous_document,
                   proof.withdrawn_version,proof.first_draft_version,proof.command_id AS rebuild_command,
                   rebuilt.command_id AS draft_rebuild_command,rc.operation_type AS rebuild_type,
                   rc.status AS rebuild_status
            FROM publication_series s
            LEFT JOIN publication_current p ON p.schedule_id=s.schedule_id
            LEFT JOIN publication_revisions r ON r.schedule_id=s.schedule_id AND r.version=COALESCE(:version,p.version)
            LEFT JOIN dated_draft_revisions d ON d.schedule_id=r.source_draft_id AND d.version=r.source_draft_version
            LEFT JOIN school_year_policy_revisions policy ON policy.year_start=d.year_start AND policy.revision=d.policy_revision
            LEFT JOIN operation_commands c ON c.command_id=r.command_id
            LEFT JOIN publication_revisions previous ON previous.schedule_id=r.schedule_id AND previous.version=r.version-1
            LEFT JOIN publication_rebuilds proof ON proof.schedule_id=r.schedule_id
                 AND proof.withdrawn_version=(SELECT MAX(b.withdrawn_version) FROM publication_rebuilds b
                    WHERE b.schedule_id=r.schedule_id AND b.withdrawn_version<r.version)
            LEFT JOIN dated_draft_revisions rebuilt ON rebuilt.schedule_id=proof.draft_id AND rebuilt.version=proof.first_draft_version
            LEFT JOIN operation_commands rc ON rc.command_id=proof.command_id
        """
        params = {"version": version}
        if identity is not None:
            query += " WHERE s.schedule_id=:identity"
            params["identity"] = identity.value
        elif identities is not None:
            query += " WHERE s.schedule_id IN :identities"
            params["identities"] = tuple(item.value for item in identities)
        statement = text(query + " ORDER BY s.schedule_id")
        if "identities" in params:
            statement = statement.bindparams(bindparam("identities", expanding=True))
        decode_pair = documents.publication if documents is not None else decode_publication_and_source
        decode_previous = documents.previous if documents is not None else decode_publication
        values = []
        frozen_policy_refs = {}
        for row in session.execute(statement, params).mappings():
            if row["document"] is None:
                raise WorkflowError("Publication current pointer or revision is missing.")
            value, canonical, source = decode_pair(row["document"], row["draft_document"])
            if (value.identity.value != row["schedule_id"] or value.version != row["version"]
                    or value.command_id != row["command_id"] or value.source.identity != row["source_draft_id"]
                    or value.source.identity != row["revision_draft"] or value.source.version != row["source_draft_version"]
                    or canonical != row["document"] or row["command_status"] != "committed"
                    or row["operation_type"] != "publication_" + value.operation
                    or source.policy_ref.year_start != row["year_start"] or source.policy_ref.revision != row["policy_revision"]
                    or source.schedule.dates[0].isoformat() != row["week_start"]
                    or draft_kind(source) != row["mode"]
                    or row["weekly_policy_revision"] != (source.policy_ref.revision if draft_kind(source) == "weekly" else None)
                    or (draft_kind(source) == "weekly" and encode_weekly_policy(source.policy_ref.policy) != row["policy_document"])):
                raise WorkflowError("Publication metadata does not identify its stored revision.")
            for _, reference in getattr(source, 'effective_policies', ()):
                if reference == source.policy_ref:
                    continue
                key = reference.year_start, reference.revision
                if key not in frozen_policy_refs:
                    frozen_policy_refs[key] = PolicySettings(TransactionPolicyRepository(session, self)).revision(*key)
                if frozen_policy_refs[key] != reference:
                    raise WorkflowError("A publication's frozen duty-date policy differs from its stored revision.")
            previous = decode_previous(row["previous_document"]) if row["previous_document"] else None
            if value.version > 1 and previous is None:
                raise WorkflowError("Publication history is incomplete.")
            validate_transition(previous, value, source)
            if value.rebuilt_from is not None:
                if (value.rebuilt_from != RebuildSource(row["withdrawn_version"], row["first_draft_version"], row["rebuild_command"])
                        or row["draft_rebuild_command"] != row["rebuild_command"]
                        or row["rebuild_type"] != "dated_draft_rebuilt" or row["rebuild_status"] != "committed"):
                    raise WorkflowError("Publication has no matching explicit rebuild proof.")
            values.append(value)
        restoration_sources = {(value.identity.value, value.restored_from[0]) for value in values if value.restored_from}
        historical_rows = {}
        if restoration_sources:
            historical_rows = {(row.schedule_id, row.version): decode_publication(row.document)
                for row in session.scalars(select(PublicationRevisionRecord).where(
                    tuple_(PublicationRevisionRecord.schedule_id, PublicationRevisionRecord.version).in_(restoration_sources)))}
        for value in values:
            if value.restored_from is not None:
                historical = historical_rows.get((value.identity.value, value.restored_from[0]))
                key = value.restored_from[1]
                old = next((cell for cell in historical.plan.cells if cell.key == key), None) if historical else None
                new = next((cell for cell in value.plan.cells if cell.key == key), None)
                if historical is None or historical.status != "published" or old is None or old.state != "assigned" or new is None or new.prefect_id != old.prefect_id:
                    raise WorkflowError("Restored publication has no matching historical person source.")
        validate_stored_retentions(session, values)
        validate_stored_weekday_consents(session, values)
        validate_stored_draft_returns(session, values)
        from nicegui_app.persistence.occupancy_proofs import validate_stored
        validate_stored(session, values)
        return tuple(values)

    def _current_publications(self, session):
        return self._read_publication_rows(session)

    def scheduled_service_report(self, *, start, end, mode="all"):
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            current = self._current_publications(session)
        return scheduled_service_minutes(current, start=start, end=end, mode=mode)

    def _publication_inputs(self, session, monday, *, exclude=None, publications=None):
        return self._publication_context(session, monday, exclude=exclude, publications=publications)[:3]

    def _publication_context(self, session, monday, *, exclude=None, publications=None):
        if isinstance(monday, CpDraft):
            people, leaves, occupied, _ = self._cp_inputs(session, monday.schedule.dates, monday.leaves,
                year_start=monday.policy_ref.year_start, exclude=exclude, publications=publications)
            return people, leaves, occupied, None
        if getattr(monday, "custom", None) is not None:
            people, leaves, occupied = self._custom_weekly_inputs(session, monday.custom, leaves=monday.custom.unavailability,
                exclude=exclude, publications=publications)
            return people, leaves, occupied, None
        if hasattr(monday, "schedule"):
            monday = monday.schedule.dates[0]
        people, leaves = self._dated_directory_inputs(session, monday)
        current = self._current_publications(session) if publications is None else publications
        active = {person.id for person in people}
        dates = {monday + timedelta(days=day) for day in range(5)}
        duties = PublishedDuties(current, session)
        occupied = []
        for item in duties.occupied:
            if item.schedule_id != exclude and item.person_id in active and item.duty_date in dates:
                occupied.append(DutyCommitment.from_occupied(item))
        # The new publication contribution is derived once, never fed back into
        # the legacy/manual stored counters from which `people` was read.
        return people_with_totals(people, ordinary_totals(duties.history)), leaves, tuple(occupied), duties

    def _correction_inputs(self, session, current):
        """Use one verified ledger for occupancy and allocation within this operation."""
        publications = self._current_publications(session)
        people, leaves, occupied, duties = self._publication_context(
            session, current.plan, exclude=current.identity, publications=publications)
        history = ordinary_history_arguments(current.plan, publications, exclude=current.identity,
                                             session=session, duties=duties)
        return people, leaves, occupied, history

    def dated_fairness_snapshot(self):
        from nicegui_app.services.ordinary_history import fairness_contributions
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            current = self._current_publications(session)
            anchors = tuple((person.id, person.history_weight, person.history_duties) for person in self._active_prefects(session))
            return {"legacyManualAnchors": anchors, "publicationContributions": fairness_contributions(current, session=session),
                    "scheduledPublicationContributions": ordinary_contributions(current),
                    "publicationVersions": tuple((value.identity, value.version) for value in current)}

    def publication_command_result(self, *, command_id):
        self._require_policy_actor()
        command_id = normalize_command_id(command_id)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            command = session.get(OperationCommandRecord, command_id)
            if command is None or command.operation_type not in _OPERATIONS:
                return None
            if command.status != "committed":
                raise WorkflowError("Publication command has no committed result.")
            value = self._read_publication_receipt(session, command_id, self._decode_operation_receipt(command.result_json))
            if self._command_backup_version(session, command_id) == 2:
                return PublicationCommandResult(command_id, value, "not_required", True, 2)
            obligation = session.scalar(select(BackupObligationRecord).where(BackupObligationRecord.command_id == command_id))
            if obligation is None or obligation.operation_type != command.operation_type:
                raise WorkflowError("Publication receipt has no matching recovery obligation.")
            completed = obligation.status == "completed"
            path = Path(obligation.backup_path) if obligation.backup_path is not None else None
        verified = completed and path is not None and path.is_file() and self.verify_backup(path).get("valid") is True
        return PublicationCommandResult(command_id, value, "verified" if verified else "pending", True)

    def _read_publication_receipt(self, session, command_id, receipt):
        if set(receipt) != {"scheduleId", "version", "documentDigest"}:
            raise WorkflowError("Invalid publication command receipt.")
        value = self._read_publication(session, PublicationId(receipt["scheduleId"]), receipt["version"])
        if value.command_id != command_id or hashlib.sha256(encode_publication(value).encode("utf-8")).hexdigest() != receipt["documentDigest"]:
            raise WorkflowError("Publication receipt does not identify its original result.")
        return value

    def reconcile_draft_return_publication(self, draft_id, *, expected_draft_version):
        """Explicit operator refresh: persist due routing, then read its safe projection."""
        from nicegui_app.services import draft_return_publication as returns
        self._require_policy_actor()
        draft_identity(draft_id)
        draft_version(expected_draft_version)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            if self._read_dated_draft(session, draft_id).version != expected_draft_version:
                raise WorkflowConflictError("The reviewed draft changed.")
        result = returns.preflight(self, draft_id)
        return {**self.draft_return_publication_review(draft_id, expected_draft_version=expected_draft_version),
            "routingBackupStatus": result.get("backupStatus"), "routingCommandId": result.get("commandId")}

    def draft_return_publication_review(self, draft_id, *, expected_draft_version):
        """Operator-safe projection: no private reasons, emails or review comments."""
        from nicegui_app.persistence.member_exchanges import ACTIVE
        from nicegui_app.persistence.models import MemberExchangeRecord
        from nicegui_app.services import draft_return_publication as returns
        from nicegui_app.services.member_exchanges import digest
        import json
        self._require_policy_actor()
        draft_identity(draft_id)
        draft_version(expected_draft_version)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            source = self._read_dated_draft(session, draft_id)
            if source.version != expected_draft_version:
                raise WorkflowConflictError("The reviewed draft changed.")
            requests = session.scalars(select(MemberExchangeRecord).where(MemberExchangeRecord.draft_id == draft_id,
                MemberExchangeRecord.status.in_(ACTIVE)).order_by(MemberExchangeRecord.id)).all()
            items = []
            for request in requests:
                document = json.loads(request.document)
                items.append({"id": request.id, "version": request.version, "proposalDigest": digest(document),
                    "status": request.status, "before": document["before"][0], "after": document["after"][0]})
            selected = [{key: item[key] for key in ("id", "version", "proposalDigest")} for item in items]
            blocker, missing = None, []
            try:
                prepared = returns.prepare(self, session, source, selected)
                ready = True
            except returns.DraftReturnBoundaryConflict as error:
                ready, blocker = False, error.code
            except (ValueError, WorkflowConflictError) as error:
                ready = False
                if str(error).startswith("NOT_CONFIGURED: "):
                    blocker, missing = "NOT_CONFIGURED", str(error).removeprefix("NOT_CONFIGURED: ").split(", ")
                else:
                    blocker = ("WAITING_RECIPIENT" if any(item["status"] == "WAITING_RECIPIENT" for item in items)
                        else "WAITING_HEAD" if any(item["status"] == "WAITING_HEAD" for item in items) else "REVIEW_CHANGED")
            paused = _paused_duties(session, source.draft, (row[3] for row in prepared)) if ready else []
            return {"items": items, "ready": ready, "blockerCode": blocker, "missingConfiguration": missing,
                **({"schedulingBlockers": paused} if paused else {}),
                "nextActor": "member" if blocker == "WAITING_RECIPIENT" else "head" if blocker in {"WAITING_HEAD", "NOT_CONFIGURED"} else "operator"}

    def initial_publication_exception_review(self, draft_id, *, expected_draft_version):
        from nicegui_app.services.initial_publication_exception import diagnose
        draft_identity(draft_id)
        draft_version(expected_draft_version)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            source = self._read_dated_draft(session, draft_id)
            if source.version != expected_draft_version:
                raise WorkflowConflictError("The reviewed draft changed; reload before publishing.")
            review, _, _, _ = diagnose(self, session, source, command_id="publication-exception-preview")
            return {"warnings": review["warnings"], "blockers": review["blockers"],
                    "externalOverlaps": review["externalOverlaps"], "fingerprint": initial_publication_fingerprint(review)}

    def publish_dated_draft(self, draft_id, *, expected_draft_version, command_id, approvals=(), draft_returns=(),
                            administrative_exception=None):
        from nicegui_app.services import draft_return_publication as returns
        draft_identity(draft_id)
        draft_version(expected_draft_version)
        selected = returns.selections(draft_returns)
        payload = {"draftId": draft_id, "expectedDraftVersion": expected_draft_version, "approvals": approval_payload(approvals)}
        if selected:
            payload["draftReturns"] = selected
        exception_audit = {}
        if administrative_exception is not None:
            from nicegui_app.services.initial_publication_exception import diagnose
            if (type(administrative_exception) is not dict
                    or set(administrative_exception) != {"fingerprint", "confirmed", "reason"}
                    or administrative_exception["confirmed"] is not True
                    or type(administrative_exception["reason"]) is not str
                    or len(administrative_exception["reason"]) > 2000
                    or type(administrative_exception["fingerprint"]) is not str or selected):
                raise ValueError("Explicitly confirm the exact initial publication exception.")
            payload["administrativeException"] = dict(administrative_exception)

        def publish(session):
            if session.scalar(select(PublicationSeriesRecord).where(PublicationSeriesRecord.source_draft_id == draft_id)) is not None:
                raise WorkflowConflictError("This draft already has a publication; use an explicit correction.")
            source = self._read_dated_draft(session, draft_id)
            if source.version != expected_draft_version:
                raise WorkflowConflictError("The reviewed draft changed; reload before publishing.")
            actor = current_operation_actor()
            grants = {}
            if administrative_exception is not None:
                review, inputs, occupancy, assignment = diagnose(self, session, source, command_id=actor.command_id)
                declaration = payload["administrativeException"]
                if (review["blockers"] or not review["warnings"] or initial_publication_fingerprint(review) != declaration["fingerprint"]):
                    raise WorkflowConflictError("The reviewed administrative exception changed; review the draft again.")
                people, leaves, occupied, publications = inputs
                duties = None
                grants = {"occupancy_exceptions": occupancy, "assignment_exceptions": assignment}
                exception_audit[INITIAL_PUBLICATION_AUDIT_KEY] = {**declaration, "review": review, "counterpartConsent": False,
                    "exceptions": [item.payload() for item in occupancy],
                    "assignmentExceptions": [item.payload() for item in assignment]}
            else:
                publications = self._current_publications(session)
                people, leaves, occupied, duties = self._publication_context(session, source.draft, publications=publications)
            prepared = returns.prepare(self, session, source, selected, people=people)
            # The write transaction has verified the current Head for this draft.
            # Keep their member identity on the command and the scoped role on its attestation.
            scope = head_roster_scope(self)
            attesting_role = actor.mode
            if scope is not None:
                role = scope[1](session)["role"]
                attesting_role = "team_head" if role == "head" else role
            evidence = record_approvals(approvals, actor_mode=attesting_role, actor_subject=actor.subject, command_id=actor.command_id)
            value = publish_draft(DraftSource.capture(draft_id, source.version, source.draft), source.draft,
                                   command_id=actor.command_id, people=people, leaves=leaves, occupied=occupied, approvals=evidence,
                                   draft_returns=tuple(sorted((row[3] for row in prepared), key=lambda item: item.seat.value)),
                                   **grants, **ordinary_history_arguments(source.draft, publications, session=session, duties=duties))
            if administrative_exception is not None:
                effective_occupancy((*publications, value))
            returns.record_applications(self, session, prepared, value)
            return value

        return self._run_publication_command("publication_published", command_id, payload, publish,
                                             expected_identity=PublicationId("ROSTER-" + draft_id[6:]), expected_result_version=1,
                                             after_recorded=lambda session, value: self._store_publication(session, None, value,
                                                 initial_exception=bool(exception_audit)),
                                             recovery_children=returns.backup_children,
                                             before_new=lambda: returns.preflight(self, draft_id), extra_audit=exception_audit)

    def correct_publication(self, identity, changes, *, expected_version, command_id, reason):
        edit_payload(changes)
        return self._change_publication(identity, expected_version, command_id, reason, "publication_corrected", changes=dict(changes))

    def change_published_open_seat(self, identity, seat, person, *, expected_version, command_id, reopen, reason="",
                                   expected_team_notice=None):
        edit_payload({seat: person})
        if type(reopen) is not bool or (not reopen and person is None):
            raise WorkflowError("Choose a person to fill an already open vacancy.")
        if type(reason) is not str:
            raise WorkflowError("Provide an optional reason as text.")
        reason = reason.strip() or ("Head reopened a published seat" if reopen else "Head filled a reopened published seat")
        return self._change_publication(identity, expected_version, command_id, reason, "publication_corrected",
            changes={seat: person}, open_seat=(seat, reopen, expected_team_notice))

    def restore_published_slot(self, identity, seat, *, from_version, expected_version, command_id, reason):
        draft_version(from_version)
        edit_payload({seat: None})
        return self._change_publication(identity, expected_version, command_id, reason, "publication_restored",
                                         seat=seat, from_version=from_version)

    def withdraw_publication(self, identity, *, expected_version, command_id, reason):
        return self._change_publication(identity, expected_version, command_id, reason, "publication_withdrawn")

    def _require_editable_publication_draft(self, session, draft_id):
        identity = PublicationId("ROSTER-" + draft_id[6:])
        if session.get(PublicationSeriesRecord, identity.value) is None:
            return
        current = self._read_publication(session, identity)
        proof = session.get(PublicationRebuildRecord, (identity.value, current.version))
        if current.status != "withdrawn" or proof is None:
            raise WorkflowConflictError("Explicitly rebuild the withdrawn publication before editing its draft.")

    def rebuild_withdrawn_publication(self, identity, *, expected_version, expected_draft_version, policy_revision, command_id, calendar_revisions=()):
        publication_identity(identity)
        for version in (expected_version, expected_draft_version, policy_revision):
            draft_version(version)
        draft_id = "DRAFT-" + identity.value[7:]
        payload = {"scheduleId": draft_id, "withdrawnVersion": expected_version,
                   "expectedVersion": expected_draft_version, "policyRevision": policy_revision}
        from nicegui_app.services.policy_calendars import calendar_review_payload
        payload.update(calendar_review_payload(calendar_revisions))

        def rebuild(session):
            current = self._read_publication(session, identity)
            source = self._read_dated_draft(session, draft_id)
            if (current.status != "withdrawn" or current.version != expected_version
                    or source.version != expected_draft_version
                    or session.get(PublicationRebuildRecord, (identity.value, expected_version)) is not None):
                raise WorkflowConflictError("Review the withdrawn version, or reopen its existing rebuild.")
            # A reopening is a versioned publication correction. Rebuild from
            # the reviewed draft's closures, preserving its approval references.
            if current.plan.custom is not None:
                from roster_policy import AssistAssignmentMode
                from nicegui_app.services.custom_workflow import prepare_custom
                plan = current.plan
                if plan.policy_ref.revision != policy_revision:
                    raise PolicyVersionConflict("Review the frozen custom policy before rebuilding.")
                return prepare_custom(self, session, draft_id, expected_draft_version, plan.policy_ref, plan.custom,
                    plan.custom.unavailability, source.draft.exceptions, getattr(plan, "assist_mode", AssistAssignmentMode.LEGACY_FIXED_WEEKDAY),
                    getattr(plan, "history_multiplier", 1.0), old=plan, rebuild=(identity.value, expected_version))
            if isinstance(current.plan, CpDraft):
                if current.plan.policy_ref.revision != policy_revision:
                    raise PolicyVersionConflict("Review the frozen CP activity policy before rebuilding.")
                return self._capture_cp(session, draft_id, expected_draft_version, source.draft,
                                        rebuild=(identity.value, expected_version))
            reference = PolicySettings(TransactionPolicyRepository(session, self)).current(current.plan.policy_ref.year_start)
            if reference.revision != policy_revision:
                raise PolicyVersionConflict("Review the current policy before rebuilding.")
            reference, effective, events = self._calendar_week(session, reference, current.plan.schedule.dates[0], calendar_revisions)
            return self._capture_dated_calculation(session, draft_id, expected_draft_version, reference, current.plan.schedule.dates[0],
                exceptions=source.draft.exceptions, assist_mode=current.plan.assist_mode,
                history_multiplier=current.plan.history_multiplier, rebuild=(identity.value, expected_version),
                assist_choices=current.plan.assist_choices, generation_seed=current.plan.generation_seed,
                effective_policies=effective, operational_events=events)

        return self._run_dated_command("dated_draft_rebuilt", command_id, payload, rebuild, expected_version=expected_draft_version)

    def republish_dated_draft(self, identity, *, expected_version, expected_draft_version, command_id, approvals=(), draft_returns=()):
        from nicegui_app.services import draft_return_publication as returns
        publication_identity(identity)
        draft_version(expected_version)
        draft_version(expected_draft_version)
        selected = returns.selections(draft_returns)
        payload = {"scheduleId": identity.value, "expectedVersion": expected_version,
                   "expectedDraftVersion": expected_draft_version, "approvals": approval_payload(approvals)}
        if selected:
            payload["draftReturns"] = selected
        previous = None

        def republish(session):
            nonlocal previous
            current = self._read_publication(session, identity)
            previous = current
            proof = session.get(PublicationRebuildRecord, (identity.value, expected_version))
            source = self._read_dated_draft(session, current.source.identity)
            if current.version != expected_version or proof is None or source.version != expected_draft_version:
                raise WorkflowConflictError("Review the latest explicit rebuild before republication.")
            publications = self._current_publications(session)
            people, leaves, occupied, duties = self._publication_context(session, source.draft, publications=publications)
            prepared = returns.prepare(self, session, source, selected, people=people)
            actor = current_operation_actor()
            evidence = record_approvals(approvals, actor_mode=actor.mode, actor_subject=actor.subject, command_id=actor.command_id)
            value = republish_draft(current, DraftSource.capture(source.schedule_id, source.version, source.draft),
                source.draft, RebuildSource(proof.withdrawn_version, proof.first_draft_version, proof.command_id),
                command_id=actor.command_id, people=people, leaves=leaves, occupied=occupied, approvals=evidence,
                draft_returns=tuple(sorted((row[3] for row in prepared), key=lambda item: item.seat.value)),
                **ordinary_history_arguments(source.draft, publications, exclude=identity, session=session, duties=duties))
            returns.record_applications(self, session, prepared, value)
            return value

        return self._run_publication_command("publication_republished", command_id, payload, republish,
            expected_identity=identity, expected_result_version=expected_version + 1,
            after_recorded=lambda session, value: self._store_publication(session, previous, value),
            recovery_children=returns.backup_children,
            before_new=lambda: returns.republish_preflight(self, identity))

    def _change_publication(self, identity, expected, command_id, reason, operation, *, changes=None, seat=None,
                            from_version=None, open_seat=None):
        publication_identity(identity)
        draft_version(expected)
        payload = {"scheduleId": identity.value, "expectedVersion": expected, "reason": reason,
                   "changes": edit_payload(changes) if changes is not None else None,
                   "seat": seat.value if seat else None, "fromVersion": from_version}
        audit = None
        if open_seat is not None:
            audit = {"headOpenSeat": {"seat": open_seat[0].value, "reopen": open_seat[1]}}
            payload.update(audit)

        def change(session):
            current = self._read_publication(session, identity)
            if current.version != expected:
                raise WorkflowConflictError("The publication changed; review its current version.")
            if operation == "publication_withdrawn":
                self._current_publications(session)  # Never silently repair a corrupt derived index.
                updated = withdraw_publication(current, reason=reason, command_id=command_id)
            else:
                people, leaves, occupied, history_args = self._correction_inputs(session, current)
                retained = current_retentions(session, current)
                reopened = None
                if open_seat is not None:
                    opening, reopen, expected_team_notice = open_seat
                    deadline = self._published_open_seat(current, opening, reopen=reopen)
                    if (changes[opening] is None and expected_team_notice is not None
                            and _vacancy_announced(session, current.plan) is not expected_team_notice):
                        raise WorkflowConflictError("The vacancy notice audience changed. Review it before publishing.")
                    from nicegui_app.persistence.notification_outbox import NEW_HEAD_REGISTRATION_GUARD
                    # The shared before-commit hook rechecks the actual start after outbox projection.
                    session.info[NEW_HEAD_REGISTRATION_GUARD] = lambda: self._require_before_seat_start(deadline)
                    reopened = opening if reopen else None
                if operation == "publication_restored":
                    historical = self._read_publication(session, identity, from_version)
                    updated = restore_slot(current, historical, seat, reason=reason, command_id=command_id,
                                            people=people, leaves=leaves, occupied=occupied, retained_weekdays=retained, **history_args)
                else:
                    updated = correct_publication(current, changes, reason=reason, command_id=command_id,
                                                   people=people, leaves=leaves, occupied=occupied,
                                                   retained_weekdays=retained, reopen=reopened, **history_args)
            return self._store_publication(session, current, updated)

        return self._run_publication_command(operation, command_id, payload, change,
            expected_identity=identity, expected_result_version=expected + 1, extra_audit=audit)

    def _store_publication(self, session, previous, value, *, pending_occupancy_command=None, initial_exception=False):
        from nicegui_app.persistence.occupancy_proofs import validate_stored, OPERATION
        from nicegui_app.services.operation_context import current_operation_actor
        new_grants = tuple(item for item in value.plan.occupancy_exceptions + value.plan.assignment_exceptions
            if previous is None or item not in previous.plan.occupancy_exceptions + previous.plan.assignment_exceptions)
        if new_grants and not initial_exception:
            parent = session.get(OperationCommandRecord, pending_occupancy_command) if pending_occupancy_command else None
            actor = current_operation_actor()
            if (parent is None or parent.operation_type != OPERATION or parent.status != "pending"
                    or actor is None or actor.command_id != pending_occupancy_command
                    or any(item.command_id != pending_occupancy_command for item in new_grants)):
                raise WorkflowError("New occupancy exceptions require their independently authorized atomic parent command.")
        if previous is not None:
            validate_stored(session, (previous,))
        source = self._read_dated_draft(session, value.source.identity, value.source.version)
        validate_transition(previous, value, source.draft)
        validate_stored_retentions(session, (value,))
        validate_stored_weekday_consents(session, (value,))
        validate_stored_draft_returns(session, (value,))
        expected_occupancy = {(item.person_id, item.duty_date, item.mode.value, item.version,
                               item.seat.business.value, item.seat.seat_index, item.team_id, item.start_minute, item.end_minute)
                              for item in effective_occupancy((previous,))} if previous else set()
        actual_occupancy = {(row.person_id, row.duty_date, row.mode, row.version, row.business, row.seat_index,
                              row.team_id, row.start_minute, row.end_minute)
            for row in session.scalars(select(PublicationOccupancyRecord).where(
                PublicationOccupancyRecord.schedule_id == value.identity.value))}
        if actual_occupancy != expected_occupancy:
            raise WorkflowError("Publication occupancy needs diagnosis; this command cannot silently rebuild it.")
        if previous is None:
            session.add(PublicationSeriesRecord(schedule_id=value.identity.value, source_draft_id=value.source.identity))
            session.flush()
        session.add(PublicationRevisionRecord(schedule_id=value.identity.value, version=value.version,
                                               source_draft_id=value.source.identity, source_draft_version=value.source.version,
                                               document=encode_publication(value), command_id=value.command_id, created_at=self._now()))
        session.flush()
        if initial_exception:
            actor = current_operation_actor()
            if previous is not None or actor is None or actor.command_id != value.command_id or not new_grants:
                raise WorkflowError("Initial administrative exceptions require their own first-publication transaction.")
            validate_stored(session, (value,))
        pointer = session.get(PublicationCurrentRecord, value.identity.value)
        if previous is None:
            if pointer is not None:
                raise WorkflowConflictError("Publication already exists.")
            session.add(PublicationCurrentRecord(schedule_id=value.identity.value, version=value.version))
        else:
            if pointer is None or pointer.version != previous.version:
                raise WorkflowConflictError("Publication current version changed.")
            pointer.version = value.version
            self._queue_obsolete_external_share_revocations(session,
                roster_week_id=value.identity, current_version=value.version,
                invalidated_by=value.command_id, now=self._now())
        session.execute(delete(PublicationOccupancyRecord).where(PublicationOccupancyRecord.schedule_id == value.identity.value))
        for item in effective_occupancy((value,)):
            session.add(PublicationOccupancyRecord(person_id=item.person_id, duty_date=item.duty_date, mode=item.mode.value,
                                                   schedule_id=item.schedule_id.value, version=item.version,
                                                   business=item.seat.business.value, seat_index=item.seat.seat_index,
                                                   team_id=item.team_id, start_minute=item.start_minute, end_minute=item.end_minute))
        from nicegui_app.persistence.member_exchanges import invalidate_for_publication
        invalidate_for_publication(session, value, command_id=value.command_id, now=self._now(), previous=previous)
        from nicegui_app.services.publication_notifications import record_event
        record_event(session, previous, value)
        session.flush()
        return value

    def _run_publication_command(self, operation, command_id, payload, action, *, expected_identity, expected_result_version,
                                 after_recorded=None, recovery_children=None, before_new=None, extra_audit=None):
        from nicegui_app.services import draft_return_publication as returns
        from nicegui_app.services.operation_context import head_roster_scope
        scope = head_roster_scope(self)
        outcome = scope[2] if scope is not None else None
        rolled_back_error = None
        command_id = normalize_command_id(command_id)
        self._require_policy_actor(command_id)
        try:
            if before_new is not None:
                with self._session() as session:
                    existing = session.get(OperationCommandRecord, command_id)
                    committed = existing is not None and existing.status == "committed"
                if not committed:
                    before_new()
            with self.maintenance.serialized_operation():
                with self._session() as session:
                    self._begin_serialized_write(session)
                    self._require_policy_actor(command_id, session=session)
                    replayed = session.get(OperationCommandRecord, command_id) is not None
                    if not replayed:
                        self._assert_business_write_admitted(operation)
                    commit_started = False
                    if outcome is not None:
                        outcome.evidence = 'unknown'
                    try:
                        command, receipt = self._claim_operation_command(session, operation_type=operation, command_id=command_id, payload=payload)
                        initial_status = 'not_required' if command.backup_policy_version == 2 else 'pending'
                        if receipt is None:
                            head_start = None
                            if scope is not None and scope[4] is not None:
                                from nicegui_app.services.publication_transfer import head_registration_deadline
                                # Capture the original authority before our own publication changes.
                                head_start = head_registration_deadline(self, session, scope[4])
                            value = action(session)
                            receipt = {"scheduleId": value.identity.value, "version": value.version,
                                       "documentDigest": hashlib.sha256(encode_publication(value).encode("utf-8")).hexdigest()}
                            self._audit(session, operation, None, {"version": value.version, "approvalCount": len(value.approvals),
                                **(extra_audit or {})})
                            self._commit_operation_command(session, record=command, result=receipt, roster_week_id=None)
                            if after_recorded is not None:
                                after_recorded(session, value)
                        else:
                            value = self._read_publication_receipt(session, command_id, receipt)
                        if value.identity != expected_identity or value.version != expected_result_version:
                            raise WorkflowError("Publication command returned a different result identity/version.")
                        if outcome is not None and replayed:
                            outcome.committed(receipt, command_id, replayed=True,
                                backup_status=initial_status, backup_policy_version=command.backup_policy_version)
                        if scope is not None and scope[4] is not None and not replayed:
                            from nicegui_app.services.publication_transfer import require_head_registration_deadline
                            # All writes are still in this owned transaction. A slow
                            # correction must not cross the duty start before commit.
                            require_head_registration_deadline(self, session, scope[4])
                            from nicegui_app.persistence.notification_outbox import NEW_HEAD_REGISTRATION_GUARD
                            from nicegui_app.services.publication_transfer import require_head_registration_before_start
                            # The actual before_commit owner checks after outbox projection/flush.
                            session.info[NEW_HEAD_REGISTRATION_GUARD] = lambda deadline=head_start: require_head_registration_before_start(self, deadline)
                        commit_started = True
                        session.commit()
                        if outcome is not None:
                            outcome.committed(receipt, command_id, replayed=replayed,
                                backup_status=initial_status, backup_policy_version=command.backup_policy_version)
                    except Exception as error:
                        if outcome is not None and not replayed and not commit_started:
                            session.rollback()
                            rolled_back_error = error
                        raise
                try:
                    disposition = self._settle_command_backup(command_id)
                    if recovery_children is not None:
                        children = recovery_children(value)
                        if children:
                            self._settle_child_backups(disposition, children)
                    status = disposition.status
                    if outcome is not None:
                        outcome.committed(receipt, command_id, replayed=replayed,
                            backup_status=status, backup_policy_version=disposition.version)
                except Exception as error:
                    if self._command_backup_fields(command_id).get("backupPolicyVersion") == 2:
                        raise
                    _LOGGER.warning("Publication committed; backup pending (%s)", type(error).__name__)
                    status = "pending"
                return PublicationCommandResult(command_id, value, status, replayed,
                    self._command_backup_fields(command_id).get("backupPolicyVersion"))
        except returns.DraftReturnBoundaryConflict as error:
            # The publication session/lease has exited: never partially commit
            # publication merely to retain the necessary timing transition.
            returns.preflight(self, error.draft_id)
            if outcome is not None and error is rolled_back_error:
                outcome.evidence = 'not_committed'
            raise
        except MaintenanceModeError as error:
            if outcome is not None and error is rolled_back_error:
                outcome.evidence = 'not_committed'
            raise WorkflowMaintenanceError(str(error)) from error
        except Exception as error:
            if outcome is not None and error is rolled_back_error:
                outcome.evidence = 'not_committed'
            raise
