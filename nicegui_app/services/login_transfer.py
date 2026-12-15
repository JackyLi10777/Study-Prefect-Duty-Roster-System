"""Separate transfer authorization from fresh verified binding completion.

The signed provider token's original issue time is not the gateway request time
or a claim of password/MFA re-entry. Old tokens and retained callbacks cannot
inherit access to the destination account after ownership changes.
"""
from sqlalchemy import select
from nicegui_app.persistence.models import (LoginIdentityRecord, LoginTransferRecord, MemberAccountRecord,
    MemberEmailRecord, GlobalGrantRecord, TeamMembershipRecord, PersonNoticeRecord)
from nicegui_app.services.member_authorization import (fresh_login_not_before, login_credential_is_fresh,
    head_authority, is_reader_only, member_business_time, resolve_actor)
from nicegui_app.services.directory_identity import membership_on
from nicegui_app.services.member_security import digest, record_event
from nicegui_app.services.workflow_types import WorkflowConflictError


class LoginTransferUnavailable(WorkflowConflictError):
    """A transfer that cannot be completed by the verified holder."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def account_proof(session, account):
    current = membership_on(session, account.prefect_id, on=member_business_time(session).membership_date)
    return {"id": account.id, "personId": account.prefect_id, "version": account.version,
        "status": account.status, "authority": account.authority,
        "currentHead": head_authority(account, current) is not None,
        "grants": [list(row) for row in session.execute(select(GlobalGrantRecord.grant, GlobalGrantRecord.version,
            GlobalGrantRecord.active).where(GlobalGrantRecord.account_id == account.id).order_by(GlobalGrantRecord.grant))],
        "memberships": [list(row) for row in session.execute(select(TeamMembershipRecord.membership_id,
            TeamMembershipRecord.membership_version, TeamMembershipRecord.role_code, TeamMembershipRecord.active)
            .where(TeamMembershipRecord.person_id == account.prefect_id).order_by(TeamMembershipRecord.membership_id))]}


def transfer_state(session, identity, target):
    source = session.get(MemberAccountRecord, identity.account_id)
    return {"source": account_proof(session, source), "destination": account_proof(session, target),
        "loginId": identity.id, "loginVersion": identity.version, "issuer": identity.issuer,
        "providerSubject": identity.provider_subject, "mailboxDigest": identity.mailbox_subject}


def pending_for(session, identity):
    transfer = session.get(LoginTransferRecord, identity.id) if identity else None
    return transfer if transfer and transfer.status == "pending" else None


def _approval_revision(session, account, *, exclude_login=None):
    """A pending transfer must still be backed by the same Head term and sign-ins."""
    if account is None:
        return None
    membership = membership_on(session, account.prefect_id, on=member_business_time(session).membership_date)
    grant = head_authority(account, membership)
    if grant is None:
        return None
    logins = [list(row) for row in session.execute(select(LoginIdentityRecord.id, LoginIdentityRecord.version)
        .where(LoginIdentityRecord.account_id == account.id, LoginIdentityRecord.bound.is_(True),
               LoginIdentityRecord.enabled.is_(True), LoginIdentityRecord.verified_at.is_not(None))
        .order_by(LoginIdentityRecord.id)) if row.id != exclude_login]
    return (1 << 48) + int(digest([grant.version, logins])[:12], 16) if logins else None


def require_fresh_transfer(session, identity, principal):
    transfer = pending_for(session, identity)
    if transfer is None:
        raise PermissionError("No authorized login transfer is pending.")
    if (principal.provider_token_issued_at is None or principal.provider_token_issued_at < transfer.minimum_issued_at
            or not login_credential_is_fresh(identity, principal)
            or principal.verified_mailbox != identity.mailbox_subject
            or principal.identity_issuer != identity.issuer or principal.identity_subject != identity.provider_subject
            or principal.subject != identity.subject or not identity.bound or identity.account_id != transfer.source_account_id):
        raise PermissionError("Verify this identity again with a provider token issued after the transfer authorization.")
    authorizer = session.get(MemberAccountRecord, transfer.authorizer_id)
    if _approval_revision(session, authorizer) != transfer.authorizer_grant_version:
        raise PermissionError("Transfer authorization was revoked. Request a new review.")
    target = session.get(MemberAccountRecord, transfer.target_account_id)
    if target is None or target.status != "active" or digest(transfer_state(session, identity, target)) != transfer.state_fingerprint:
        raise WorkflowConflictError("The transfer's account or privilege evidence changed. Request a new review.")
    return transfer, target


def complete(portal, session, identity, principal, command_id):
    transfer, target = require_fresh_transfer(session, identity, principal)
    workflow = portal._workflow
    source = session.get(MemberAccountRecord, transfer.source_account_id)
    before = transfer_state(session, identity, target)
    identity.account_id, identity.enabled = target.id, True
    identity.valid_after = max(identity.valid_after, transfer.minimum_issued_at)
    identity.verified_at, identity.command_id = workflow._now(), command_id
    identity.version += 1
    source.version += 1
    target.version += 1
    transfer.status, transfer.command_id = "completed", command_id
    transfer.version += 1
    # The initial mailbox was an authorization intent, not durable ownership.
    # Its original command remains immutable; do not leave an obsolete lookup
    # capable of provisioning the former owner from this transferred mailbox.
    mailbox = session.get(MemberEmailRecord, source.prefect_id)
    if mailbox and mailbox.subject == identity.mailbox_subject:
        session.delete(mailbox)
    session.flush()
    actor = resolve_actor(session, principal, require_team=False)
    record_event(session, workflow, command_id=command_id, actor=actor, target=target, kind="login_transfer_completed",
        evidence={"before": before, "authorizerId": transfer.authorizer_id,
                  "providerTokenIssuedAt": principal.provider_token_issued_at, "validAfter": identity.valid_after})
    session.add(PersonNoticeRecord(event_id=digest([command_id, "login_transfer_completed"]), person_id=source.prefect_id,
        kind="login_transfer_completed", command_id=command_id, created_at=workflow._now()))
    return {"status": "active", "accountId": target.id, "bindingTransferred": True, "notificationRecorded": True}


class LoginTransfer:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def _preview(self, session, principal, login_id, target_account_id, *, cancel=False):
        actor = resolve_actor(session, principal, system_admin=True, require_team=False)
        identity = session.get(LoginIdentityRecord, login_id)
        target = session.get(MemberAccountRecord, target_account_id)
        if identity is None or not identity.bound or identity.verified_at is None or target is None or target.id == identity.account_id:
            raise WorkflowConflictError("Select a verified bound identity and a different destination account.")
        transfer = pending_for(session, identity)
        if cancel:
            if transfer is None or transfer.target_account_id != target.id:
                raise WorkflowConflictError("Select the existing pending transfer.")
        else:
            if target.status != "active" or transfer is not None:
                raise WorkflowConflictError("Destination must be active and this identity must have no pending transfer.")
            if getattr(self.workflow, "local_contract", {}).get("syntheticOnly"):
                raise LoginTransferUnavailable("fixed_trial_login")
            if target.account_kind == "teacher_reader" and is_reader_only(target, membership_on(
                    session, target.prefect_id, on=member_business_time(session).membership_date)):
                raise LoginTransferUnavailable("reader_destination")
            if identity.account_id == actor.account.id and _approval_revision(
                    session, actor.account, exclude_login=identity.id) is None:
                raise LoginTransferUnavailable("last_approver_login")
            self.portal.security()._preview(session, principal, identity.account_id, "disable_login",
                expected_version=session.get(MemberAccountRecord, identity.account_id).version, login_id=identity.id)
        proof = {**transfer_state(session, identity, target), "actorEvidence": actor.evidence(),
            "transferVersion": transfer.version if transfer else None, "cancel": cancel,
            "freshVerificationRequired": not cancel, "credentialsAndPrivilegesNotCombined": True}
        return {**proof, "fingerprint": digest(proof)}, actor, identity, target

    def preview(self, login_id, target_account_id, *, cancel=False):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, principal, login_id, target_account_id, cancel=cancel)[0]

    def apply(self, login_id, target_account_id, *, fingerprint, confirmed, command_id, reason="", cancel=False):
        if confirmed is not True or type(reason) is not str or len(reason) > 2000 or type(cancel) is not bool:
            raise ValueError("Explicitly confirm the transfer impact.")
        principal = self.portal._guard()
        def perform(session):
            review, actor, identity, target = self._preview(session, principal, login_id, target_account_id, cancel=cancel)
            if review["fingerprint"] != fingerprint:
                raise WorkflowConflictError("The transfer impact changed. Review current accounts.")
            source = session.get(MemberAccountRecord, identity.account_id)
            transfer = session.get(LoginTransferRecord, identity.id)
            identity.enabled = False
            identity.version += 1
            identity.command_id = command_id
            source.version += 1
            if cancel:
                transfer.status = "cancelled"
            else:
                if transfer is None:
                    transfer = LoginTransferRecord(login_id=identity.id, version=0)
                    session.add(transfer)
                transfer.source_account_id, transfer.target_account_id = source.id, target.id
                transfer.authorizer_id = actor.account.id
                with session.no_autoflush:
                    # The SQL projection still sees the sign-in being disabled in this transaction.
                    transfer.authorizer_grant_version = _approval_revision(session, actor.account, exclude_login=identity.id)
                if transfer.authorizer_grant_version is None:
                    raise WorkflowConflictError("Another current Head must approve the transfer of this sign-in.")
                transfer.minimum_issued_at = max(identity.valid_after, fresh_login_not_before(self.workflow._now()))
                transfer.status = "pending"
                # ORM defaults do not exist until flush; keep the row complete.
                with session.no_autoflush:
                    transfer.state_fingerprint = digest(transfer_state(session, identity, target))
            transfer.version += 1
            transfer.command_id = command_id
            kind = "login_transfer_cancelled" if cancel else "login_transfer_prepared"
            record_event(session, self.workflow, command_id=command_id, actor=actor, target=source, kind=kind,
                evidence={"review": review, "reason": reason, "minimumIssuedAt": transfer.minimum_issued_at})
            session.add(PersonNoticeRecord(event_id=digest([command_id, kind]), person_id=target.prefect_id,
                kind=kind, command_id=command_id, created_at=self.workflow._now()))
            return {"loginId": identity.id, "sourceAccountId": source.id, "targetAccountId": target.id,
                "status": transfer.status, "verificationRequired": not cancel, "notificationRecorded": True,
                "verificationNotBefore": transfer.minimum_issued_at,
                "loginRemainsDisabled": True}
        return self.portal._command("login_transfer_changed", command_id,
            {"loginId": login_id, "targetAccountId": target_account_id, "fingerprint": fingerprint, "reason": reason, "cancel": cancel},
            perform, system_admin=True)
