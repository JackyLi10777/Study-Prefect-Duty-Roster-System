"""Explicit, time-limited appointments reviewed by a named federated member."""
import json
import os
from datetime import timezone

from sqlalchemy import select

from nicegui_app.member_identity import federated_subject, valid_member_subject
from nicegui_app.persistence.models import (
    GlobalGrantRecord, LoginIdentityRecord, LoginTransferRecord, MemberAccountRecord,
    PersonNoticeRecord, PersonRecord,
)
from nicegui_app.services.directory_identity import membership_on
from nicegui_app.services.identity_links import display_target
from nicegui_app.services.member_authorization import fresh_login_not_before, member_business_time, resolve_actor
from nicegui_app.services.member_security import digest, record_event
from nicegui_app.services.workflow_types import WorkflowConflictError


GRANT = "system_administrator"
SETTING = "SING_YIN_ADMIN_APPOINTMENT"


def _mandate(session, principal, actor):
    """The browser cannot choose the approver, recipient or authority being replaced."""
    raw = os.getenv(SETTING)
    if (not raw or os.getenv("SING_YIN_APP_MODE") != "official"
            or os.getenv("SING_YIN_REQUIRE_GATEWAY_PRINCIPAL") != "1"
            or os.getenv("SING_YIN_LOCAL_MAINTENANCE") != "0"):
        return None
    try:
        plan = json.loads(raw)
    except ValueError:
        return None
    if (type(plan) is not dict or set(plan) != {"action", "reviewer", "reviewerPerson", "recipient",
            "recipientPerson", "previous", "startsAt", "expiresAt"}
            or plan["action"] not in ("initial", "handover", "recovery")
            or not all(type(plan[k]) is str and plan[k] for k in ("reviewerPerson", "recipientPerson"))
            or plan["reviewer"] != principal.subject or plan["reviewerPerson"] != actor.person.id
            or plan["reviewerPerson"] == plan["recipientPerson"]
            or not valid_member_subject(plan["recipient"]) or plan["recipient"] == principal.subject
            or type(plan["startsAt"]) is not int or type(plan["expiresAt"]) is not int
            or type(plan["previous"]) is not str or len(plan["previous"]) > 64
            or (plan["action"] == "initial") != (plan["previous"] == "")):
        return None
    now = int(member_business_time(session).utc_now.replace(tzinfo=timezone.utc).timestamp())
    if (actor.account.account_kind != "member" or not principal.identity_issuer or not principal.identity_subject
            or principal.subject != federated_subject(principal.identity_issuer, principal.identity_subject)
            or principal.verified_mailbox != actor.identity.mailbox_subject
            or principal.provider_token_issued_at is None or principal.provider_token_issued_at < plan["startsAt"]
            or not 0 < plan["startsAt"] <= now < plan["expiresAt"]
            or display_target(session, actor.person.id).id != actor.person.id):
        return None
    return plan


def _review(session, actor, plan):
    """Rebuild the exact before-state in the command's serialized transaction."""
    current = select(GlobalGrantRecord).where(GlobalGrantRecord.grant == GRANT)
    previous = outgoing = None
    if plan["action"] == "initial":
        if (session.scalar(current.limit(1)) is not None
                or os.getenv("SING_YIN_INITIAL_HEAD_SUBJECT") != plan["recipient"]):
            return None
    else:
        previous = session.scalar(current.where(GlobalGrantRecord.active.is_(True),
            GlobalGrantRecord.command_id == plan["previous"]))
        if previous is None or (plan["action"] == "handover") != (previous.account_id == actor.account.id):
            return None
        outgoing = session.get(MemberAccountRecord, previous.account_id)
        if outgoing is None:
            return None

    login = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == plan["recipient"]))
    if (not login or not login.bound or not login.enabled or not login.verified_at or not login.provider_subject
            or not login.issuer or login.subject != federated_subject(login.issuer, login.provider_subject)):
        return None
    target = session.get(MemberAccountRecord, login.account_id)
    if (not target or target.status != "active" or target.account_kind != "member"
            or target.prefect_id != plan["recipientPerson"] or target.id == actor.account.id):
        return None
    person = display_target(session, target.prefect_id)
    if person.id != target.prefect_id:
        return None
    membership = None
    if plan["action"] == "initial":
        membership = membership_on(session, person.id, on=member_business_time(session).membership_date)
        if (target.authority != "head" or not membership or not membership.active or membership.role_code != "head"):
            return None
    grant = session.get(GlobalGrantRecord, (target.id, GRANT))
    if grant and grant.active:
        return None
    logins = session.scalars(select(LoginIdentityRecord).where(LoginIdentityRecord.account_id == target.id,
        LoginIdentityRecord.bound.is_(True), LoginIdentityRecord.enabled.is_(True)).order_by(LoginIdentityRecord.id)).all()
    if (any(not row.verified_at for row in logins) or session.scalar(select(LoginTransferRecord.login_id).where(
            LoginTransferRecord.status == "pending", (LoginTransferRecord.target_account_id == target.id)
            | (LoginTransferRecord.source_account_id == target.id)).limit(1))):
        return None
    old_name = session.get(PersonRecord, outgoing.prefect_id).name_zh if outgoing else None
    review = dict(action=plan["action"], name=person.name_zh, previousName=old_name,
                  emails=[row.email for row in logins])
    evidence = dict(mandate=digest(plan), reviewer=actor.evidence(), account=target.id, version=target.version,
                    recipient=person.id, login=login.id, identities=[[row.id, row.version] for row in logins],
                    headMembership=[membership.membership_id, membership.membership_version] if membership else None,
                    priorVersion=grant.version if grant else 0,
                    outgoing=[outgoing.id, previous.version, previous.command_id] if previous else None)
    review["fingerprint"] = digest([review, evidence])
    return review, evidence, target, grant, logins, outgoing, previous


def preview(session, principal, actor):
    plan = _mandate(session, principal, actor)
    if not plan:
        return None
    current = _review(session, actor, plan)
    return current[0] if current else None


def appoint(portal, *, fingerprint, confirmed, command_id):
    if confirmed is not True or not fingerprint:
        raise ValueError("Review and confirm the administrator appointment.")
    principal = portal._guard()
    actor = plan = None

    def authorize(session):
        nonlocal actor, plan
        actor = resolve_actor(session, principal, require_team=False)
        plan = _mandate(session, principal, actor)
        if plan is None:
            raise PermissionError("This appointment is not available.")

    def perform(session):
        current = _review(session, actor, plan)
        if not current or current[0]["fingerprint"] != fingerprint:
            raise WorkflowConflictError("The appointment changed. Review it again.")
        review, evidence, target, grant, logins, outgoing, previous = current
        now = portal._workflow._now()
        cutoff = fresh_login_not_before(now)
        # No credential issued before approval inherits new account-wide access.
        for login in logins:
            login.valid_after = max(login.valid_after, cutoff)
            login.version += 1
        target.version += 1
        if previous:
            previous.active = False
            previous.version += 1
            previous.command_id = command_id
            session.add(PersonNoticeRecord(event_id=digest([command_id, "administrator_revoked"]),
                person_id=outgoing.prefect_id, kind="administrator_revoked", command_id=command_id, created_at=now))
        if grant is None:
            grant = GlobalGrantRecord(account_id=target.id, grant=GRANT, version=0)
            session.add(grant)
        grant.version += 1
        grant.active = True
        grant.command_id = command_id
        record_event(session, portal._workflow, command_id=command_id, actor=actor, target=target,
            kind="administrator_" + review["action"], evidence={**evidence, "fingerprint": fingerprint,
                "grantVersion": grant.version, "verificationNotBefore": cutoff})
        return dict(action=review["action"], fingerprint=fingerprint, verificationNotBefore=cutoff)

    return portal._observed_command("administrator_appointed", command_id, {"fingerprint": fingerprint},
        perform, account_only=True, authorize_before_claim=authorize)
