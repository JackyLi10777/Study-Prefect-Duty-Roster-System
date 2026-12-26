"""Bounded persistent rechecks/deadlines; no consent or policy approval power."""
import asyncio
import logging
from uuid import uuid4
from sqlalchemy import and_, or_, select
from nicegui_app.persistence.member_exchanges import ACTIVE, event, finish, reservation_key, reservation_party, reservation_model
from nicegui_app.persistence.models import (MemberExchangeRecord, MemberAccountRecord, MemberEmailRecord,
    DatedPersonRecord)
from nicegui_app.services.operation_context import OperationActor, bind_operation_actor
from nicegui_app.services.member_exchange_validation import live_exchange, proposed_correction
from nicegui_app.services.workflow_types import WorkflowConflictError
from roster_core.publication import PublicationError
from nicegui_app.services.member_exchange_timing import boundary_due, pending_transition
from nicegui_app.services.member_authorization import member_business_time


def _due(now, *, membership_date):
    from nicegui_app.services.member_authorization import has_verified_login
    active_accounts = select(MemberAccountRecord.id).join(DatedPersonRecord, DatedPersonRecord.id == MemberAccountRecord.prefect_id).where(
        MemberAccountRecord.status == "active", DatedPersonRecord.active.is_(True), DatedPersonRecord.team_id == "study_prefects",
        DatedPersonRecord.starts_on <= membership_date, DatedPersonRecord.ends_before > membership_date, has_verified_login())
    return or_(boundary_due(now), and_(MemberExchangeRecord.status == "WAITING_RECIPIENT", MemberExchangeRecord.reply_deadline <= now),
        and_(MemberExchangeRecord.status.in_(ACTIVE), or_(MemberExchangeRecord.final_deadline <= now,
            MemberExchangeRecord.needs_recheck.is_(True), MemberExchangeRecord.applicant_id.not_in(active_accounts),
            MemberExchangeRecord.recipient_id.not_in(active_accounts))))


def recheck_pending(workflow, session, request):
    """Read-only assessment for a changed request, shared by the detail page and the worker."""
    document, current, policy, timing = live_exchange(workflow, session, request)
    if timing["closed"]:
        raise WorkflowConflictError("The final cutoff passed.")
    for index, item in enumerate(document["before"]):
        claim = session.get(reservation_model(request), reservation_key(request, item))
        target_invitation = reservation_party(document, index) == "recipient" and request.status == "WAITING_RECIPIENT"
        if ((claim is None and not target_invitation) or (claim is not None and claim.request_id != request.id)):
            raise WorkflowConflictError("The reviewed assignment reservation is no longer available.")
    # Conditional feasibility only. This function has no write/publication/
    # acceptance path, including when a requested one-off is not consented yet.
    proposed_correction(workflow, session, request, current, document, command_id="exchange-recheck-preview")
    return document, policy, timing


def reconcile_exchanges(workflow, *, draft_id=None, check_caller=None):
    """An idle tick is read-only; one bounded batch uses one command/backup."""
    if workflow.sessions is None:
        return {"processed": 0}
    now = workflow._now()
    with workflow._session() as session:
        if check_caller is not None:
            workflow._begin_consistent_read(session)
            check_caller(session)
        scope = MemberExchangeRecord.draft_id == draft_id if draft_id is not None else True
        if session.scalar(select(MemberExchangeRecord.id).where(_due(now, membership_date=member_business_time(session).membership_date), scope).limit(1)) is None:
            return {"processed": 0}
    command_id = "exchange-recheck:" + uuid4().hex
    actor = OperationActor("collaboration_automation", "exchange-reconciler", "internal", command_id)
    with bind_operation_actor(actor), workflow.maintenance.serialized_operation():
        with workflow._session() as session:
            workflow._begin_serialized_write(session)
            if check_caller is not None:
                check_caller(session)
            now = workflow._now()
            requests = session.scalars(select(MemberExchangeRecord).where(_due(now, membership_date=member_business_time(session).membership_date), scope).order_by(
                MemberExchangeRecord.updated_at, MemberExchangeRecord.id).limit(20)).all()
            if not requests:
                return {"processed": 0}
            workflow._assert_business_write_admitted("exchange_requests_reconciled")
            command, _ = workflow._claim_operation_command(session, operation_type="exchange_requests_reconciled",
                command_id=command_id, payload={"requests": [[item.id, item.version] for item in requests]})
            invalidated = expired = routed = reconfirmation = 0
            for request in requests:
                reply = request.status == "WAITING_RECIPIENT" and request.reply_deadline is not None and now >= request.reply_deadline
                if reply or (request.final_deadline is not None and now >= request.final_deadline):
                    basis = "reply_deadline" if reply else "final_cutoff"
                    cause = "unanswered_reply_expired" if reply else "application_cutoff_passed"
                else:
                    try:
                        document, policy, timing = recheck_pending(workflow, session, request)
                    except (ValueError, WorkflowConflictError, PublicationError):
                        basis, cause = "live_revalidation", "account_eligibility_or_reservation_changed"
                    else:
                        request.needs_recheck = False
                        transition = pending_transition(session, request, document, policy, timing)
                        if transition:
                            from nicegui_app.services.member_exchanges import digest, utc
                            evidence = {"proposalDigest": digest(document), "policyRevision": request.policy_revision,
                                "ordinaryCutoff": utc(timing["ordinaryCutoff"]), "processedAt": utc(now),
                                "previousStatus": request.status, "application": transition}
                            if transition == "NEEDS_RECONFIRMATION":
                                finish(session, request, transition, actor_id=None, basis="policy_boundary",
                                    command_id=command_id, now=now, evidence=evidence)
                                reconfirmation += 1
                            else:
                                request.status, request.updated_at = transition, now
                                request.version += 1
                                event(session, request, "ROUTED_TO_HEAD", membership_date=member_business_time(session).membership_date, actor_id=None, basis="policy_boundary",
                                    command_id=command_id, now=now, evidence=evidence)
                                routed += 1
                        continue
                finish(session, request, "EXPIRED" if reply else "INVALIDATED", actor_id=None,
                    basis=basis, command_id=command_id, now=now,
                    evidence={"processedAt": now.isoformat()+"Z", "cause": cause})
                expired += int(reply)
                invalidated += int(not reply)
            receipt = {"processed": len(requests), "expired": expired, "invalidated": invalidated,
                "routed": routed, "reconfirmation": reconfirmation}
            workflow._audit(session, "exchange_requests_reconciled", None, receipt)
            workflow._commit_operation_command(session, record=command, result=receipt, roster_week_id=None)
            session.commit()
        try:
            disposition = workflow._settle_command_backup(command_id)
            backup = disposition.status
        except Exception:
            if workflow._command_backup_fields(command_id).get("backupPolicyVersion") == 2:
                raise
            backup = "pending"
        return {**receipt, "commandId": command_id, **workflow._command_backup_fields(command_id, backup)}


def install_exchange_jobs(app, workflow):
    """Technical polling cadence, not a school-policy duration or client timer."""
    task = None
    async def loop():
        from nicegui import run
        from nicegui_app.services.reciprocal_settlement import reconcile_reciprocal
        while True:
            for job in (reconcile_exchanges, reconcile_reciprocal):
                try:
                    await run.io_bound(job, workflow)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    logging.getLogger(__name__).warning("%s deferred (%s)", job.__name__, type(error).__name__)
            await asyncio.sleep(30)
    async def start():
        nonlocal task
        task = asyncio.create_task(loop(), name="member-exchange-reconciliation")
    async def stop():
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    app.on_startup(start)
    app.on_shutdown(stop)
