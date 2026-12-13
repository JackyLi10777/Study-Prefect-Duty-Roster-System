"""Explicit global obligation exceptions, not bilateral consent or Head action."""
import json
from sqlalchemy import select, or_, func, and_
from roster_core.command_identity import normalize_command_id
from nicegui_app.persistence.models import (
    ReciprocalObligationRecord, ReciprocalEventRecord, MemberExchangeRecord,
    MemberAccountRecord, PersonRecord, OperationCommandRecord, PersonNoticeRecord, TeamMembershipRecord,
)
from nicegui_app.persistence.member_exchanges import ACTIVE, finish
from nicegui_app.persistence.reciprocal import transition
from nicegui_app.services.study_exception_scope import administrative_scope, require_request_command, require_request_scope, request_in_year
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.member_reciprocal import MemberReciprocal
from nicegui_app.services.obligation_ownership import parties
from nicegui_app.services.member_security import digest
from nicegui_app.services.identity_correction import record_data
from nicegui_app.services.workflow_types import WorkflowConflictError

BASIS = "system_administrator_override"
ACTION = "SYSTEM_OBLIGATION_WAIVED"
OPERATION = "system_obligation_waived"
OUTSTANDING = {"WAITING_RETURN", "RETURN_PROPOSED", "RETURN_EFFECTIVE", "UNFULFILLED", "NEEDS_COORDINATION"}


def verified_system_waiver(session, obligation, event):
    """Read historical grant evidence, not today's possibly revoked authority."""
    evidence = json.loads(event.evidence)
    command = session.get(OperationCommandRecord, event.command_id)
    receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
    actor = evidence.get("actorEvidence", {})
    first = session.get(MemberExchangeRecord, obligation.id)
    if (command is None or command.operation_type != OPERATION or event.action != ACTION or event.actor_basis != BASIS
            or event.actor_id is None or actor.get("accountId") != event.actor_id
            or type(actor.get("globalGrantVersion")) is not int or actor["globalGrantVersion"] < 1
            or receipt.get("actorEvidence") != actor or receipt.get("id") != obligation.id
            or receipt.get("version") != event.version or receipt.get("status") != "WAIVED"
            or receipt.get("basis") != BASIS or receipt.get("effectDigest") != digest(evidence)
            or evidence.get("counterpartConsent") is not False or type(evidence.get("reason")) is not str
            or first is None or evidence.get("originalParties") != [first.applicant_id, first.recipient_id]
            or evidence.get("originDigest") != digest(json.loads(first.document))
            or obligation.status != "WAIVED"):
        raise WorkflowConflictError("The global waiver lacks its exact committed authority and effect evidence.")
    from nicegui_app.services.member_exchanges import utc
    return {"version": event.version, "basis": BASIS, "createdAt": utc(event.created_at), "evidence": evidence}


class SystemObligations:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def page(self, *, page=1):
        principal = self.portal._guard()
        if type(page) is not int or page < 1:
            raise ValueError("Choose a positive page.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, scope = administrative_scope(self.portal, session, principal)
            year = scope["yearStart"]
            rows = session.execute(select(ReciprocalObligationRecord, MemberExchangeRecord)
                .join(MemberExchangeRecord, MemberExchangeRecord.id == ReciprocalObligationRecord.id)
                .where(request_in_year(year))
                .order_by(ReciprocalObligationRecord.updated_at.desc(), ReciprocalObligationRecord.id)
                .offset((page-1)*20).limit(21)).all()
            has_next, rows = len(rows) > 20, rows[:20]
            accounts = {party for _, request in rows for party in (request.applicant_id, request.recipient_id)}
            labels = {account.id: {"accountId": account.id, "personId": person.id, "name": person.name_zh}
                for account, person in session.execute(select(MemberAccountRecord, PersonRecord).join(PersonRecord,
                    PersonRecord.id == MemberAccountRecord.prefect_id).where(MemberAccountRecord.id.in_(accounts)))}
            return {"scope": scope, "page": page, "hasNext": has_next, "items": [{"id": row.id, "version": row.version, "status": row.status,
                "coverDate": json.loads(request.document)["after"][0]["date"],
                "applicant": labels[request.applicant_id], "recipient": labels[request.recipient_id]} for row, request in rows]}

    def _preview(self, session, principal, identity, expected_version):
        actor, scope = administrative_scope(self.portal, session, principal)
        require_request_scope(self.portal, session, identity)
        obligation = session.get(ReciprocalObligationRecord, identity)
        first = session.get(MemberExchangeRecord, identity)
        if obligation is None or first is None or type(expected_version) is not int or obligation.version != expected_version:
            raise WorkflowConflictError("Review the current obligation version.")
        state = MemberReciprocal(self.portal)._obligation_output(session, obligation, first, actor.account)
        state["role"] = "system_administrator"
        pending = list(session.scalars(select(MemberExchangeRecord).where(MemberExchangeRecord.status.in_(ACTIVE),
            or_(MemberExchangeRecord.id.in_([obligation.return_request_id, obligation.waiver_request_id]),
                # An already-open reversal must not survive a changed obligation.
                and_(func.json_extract(MemberExchangeRecord.document, "$.originalRequestId") == identity,
                     func.json_extract(MemberExchangeRecord.document, "$.kind") == "REVERSAL"))).order_by(MemberExchangeRecord.id)))
        for request in pending:
            require_request_scope(self.portal, session, request.id)
        effect = {"scope": scope, "id": identity, "version": obligation.version, "state": state, "obligation": record_data(obligation),
            "originalParties": [first.applicant_id, first.recipient_id], "originDigest": digest(json.loads(first.document)),
            "pendingRequests": [record_data(row) for row in pending], "actorEvidence": actor.evidence(),
            "basis": BASIS, "counterpartConsent": False, "dutiesUnchanged": True, "serviceMinutesUnchanged": True,
            "blockers": [] if obligation.status in OUTSTANDING else ["obligation_not_outstanding"],
            "nextActor": "system_administrator"}
        return {**effect, "fingerprint": digest(effect)}, actor, obligation, first, pending

    def preview(self, identity, *, expected_version):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, principal, identity, expected_version)[0]

    def waive(self, identity, *, expected_version, fingerprint, confirmed, command_id, reason=""):
        from nicegui_app.services.command_outcome import CommandOutcome
        outcome = CommandOutcome()
        try:
            return self._waive(identity, expected_version=expected_version, fingerprint=fingerprint,
                confirmed=confirmed, command_id=command_id, reason=reason, outcome=outcome)
        except Exception as error:
            # Preserve the established exception type and the actual transaction evidence.
            error._command_outcome = outcome
            raise

    def _waive(self, identity, *, expected_version, fingerprint, confirmed, command_id, reason, outcome):
        if confirmed is not True or type(reason) is not str or len(reason) > 2000:
            raise ValueError("Confirm the explicit global exception and its effects. Reason is optional.")
        principal = self.portal._guard()
        command_id = normalize_command_id(command_id)
        def perform(session):
            review, actor, obligation, first, pending = self._preview(session, principal, identity, expected_version)
            if review["fingerprint"] != fingerprint or review["blockers"]:
                raise WorkflowConflictError("The reviewed obligation or authority changed. Nothing was waived.")
            # Retire only reviewed pending proposals; never undo an effective duty.
            for request in pending:
                if request.status in ACTIVE:
                    finish(session, request, "INVALIDATED", actor_id=actor.account.id, basis=BASIS,
                        command_id=command_id, now=self.workflow._now(), evidence={"cause": "explicit_global_waiver", "obligationId": identity}, notify=False)
            evidence = {"actorEvidence": actor.evidence(), "scope": review["scope"], "originalParties": review["originalParties"],
                "originDigest": review["originDigest"], "reviewedVersion": expected_version,
                "reviewFingerprint": fingerprint, "reason": reason, "counterpartConsent": False,
                "retiredRequests": [row.id for row in pending], "dutiesUnchanged": True, "serviceMinutesUnchanged": True}
            transition(session, obligation, "WAIVED", ACTION, actor_id=actor.account.id, basis=BASIS,
                command_id=command_id, now=self.workflow._now(), evidence=evidence)
            obligation.waiver_request_id = None
            ownership = parties(session, first)
            recipients = set(ownership["originalPeople"] + ownership["people"])
            day = member_business_time(session).membership_date
            recipients.update(session.scalars(select(TeamMembershipRecord.person_id).where(
                TeamMembershipRecord.team_id == review["scope"]["teamId"], TeamMembershipRecord.active.is_(True),
                TeamMembershipRecord.role_code == "head", TeamMembershipRecord.starts_on <= day,
                TeamMembershipRecord.ends_before > day)))
            for person_id in recipients:
                session.add(PersonNoticeRecord(event_id=digest([command_id, ACTION]), person_id=person_id,
                    kind="system_obligation_waived", command_id=command_id, created_at=self.workflow._now()))
            return {"id": identity, "version": obligation.version, "status": "WAIVED", "basis": BASIS,
                "scope": review["scope"], "effectDigest": digest(evidence), "notificationRecorded": True, "publications": []}
        return self.portal._command(OPERATION, command_id,
            {"id": identity, "expectedVersion": expected_version, "fingerprint": fingerprint, "reason": reason},
            perform, system_admin=True, _outcome=outcome,
            authorize_before_claim=lambda session: require_request_command(self.portal, session, principal, identity, command_id))
