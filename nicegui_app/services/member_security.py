"""Version-bound account controls; every capability is resolved at commit time."""
from contextlib import contextmanager
from datetime import date
import hashlib
import json
import re
from sqlalchemy import select, func, false
from nicegui_app.member_identity import new_login_email, member_subject
from nicegui_app.persistence.models import (MemberAccountRecord, LoginIdentityRecord, LoginTransferRecord, TeamMembershipRecord,
    IdentitySecurityEventRecord, PersonNoticeRecord, PersonRecord, MemberEmailRecord, PersonMergeRecord, TeacherReaderRecord)
from nicegui_app.services.member_authorization import fresh_login_not_before, resolve_actor, member_business_time
from nicegui_app.services.workflow_types import WorkflowConflictError


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def record_event(session, workflow, *, command_id, actor, target, kind, evidence):
    session.add(IdentitySecurityEventRecord(command_id=command_id, actor_account_id=actor.account.id,
        target_account_id=target.id, kind=kind, evidence=json.dumps(evidence, sort_keys=True), created_at=workflow._now()))
    event_id = digest([command_id, kind])
    session.add(PersonNoticeRecord(event_id=event_id, person_id=target.prefect_id, kind=kind,
        command_id=command_id, created_at=workflow._now()))


_PAGE_SIZE = 20


def current_study_class(day):
    """Class for this person today. A gap or overlapping memberships have no single answer."""
    term = TeamMembershipRecord
    return select(func.max(term.class_name)).where(
        term.person_id == PersonRecord.id, term.team_id == "study_prefects", term.active.is_(True),
        term.starts_on <= day, term.ends_before > day).having(func.count() == 1).scalar_subquery()


def _page_window(session, statement, requested):
    total = session.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
    pages = max(1, (total + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = min(requested, pages)
    offset = (page - 1) * _PAGE_SIZE
    return statement.offset(offset).limit(_PAGE_SIZE), dict(page=page, pages=pages, total=total,
        first=offset + 1 if total else 0, last=min(total, offset + _PAGE_SIZE))


# Older callers can supply free-form command IDs. Expose generated references
# verbatim; the unique event sequence locates the original command in all cases.
_ACCOUNT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_COMMAND_REFERENCE = re.compile(r"(?:" + _ACCOUNT_ID.pattern + r"|"
    r"(?:security|binding-transfer|lifecycle-(?:policy|release|hold|dispose)):[0-9a-f]{32})")


class MemberSecurity:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def page(self):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor = resolve_actor(session, principal, require_team=False, allow_reader=True)
            logins = session.scalars(select(LoginIdentityRecord).where(LoginIdentityRecord.account_id == actor.account.id)
                .order_by(LoginIdentityRecord.id)).all()
            # Transfers and handovers notify both parties under one security event.
            notices = session.scalars(select(PersonNoticeRecord)
                .join(IdentitySecurityEventRecord, IdentitySecurityEventRecord.command_id == PersonNoticeRecord.command_id)
                .where(PersonNoticeRecord.person_id == actor.person.id)
                .order_by(PersonNoticeRecord.created_at.desc(), PersonNoticeRecord.event_id).limit(20)).all()
            merge = session.get(PersonMergeRecord, actor.person.id)
            from nicegui_app.services.identity_links import display_target
            canonical = display_target(session, actor.person.id)
            result = {"accountId": actor.account.id, "version": actor.account.version, "name": actor.person.name_zh,
                "boundPersonId": actor.person.id, "canonicalPersonId": canonical.id, "canonicalName": canonical.name_zh,
                "identityCorrectionVersion": merge.version if merge and merge.active else None,
                "systemAdministrator": actor.global_grant is not None, "membershipActive": bool(actor.membership and actor.membership.active),
                "teamHead": actor.global_grant is not None,
                "logins": [{"id": row.id, "email": row.email, "enabled": row.enabled, "bound": row.bound,
                    "verified": row.verified_at is not None, "version": row.version, "current": row.id == actor.identity.id} for row in logins],
                "notices": [{"eventId": row.event_id, "kind": row.kind, "createdAt": row.created_at.isoformat()} for row in notices]}

            return result

    def appoint_administrator(self, **kwargs):
        # An already-open page may still submit the former appointment form.
        raise PermissionError("System access follows the current Head appointment.")

    @contextmanager
    def _admin_read(self):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            resolve_actor(session, principal, system_admin=True, require_team=False)
            yield session

    def recheck_admin_access(self):
        # While private history is open, check the grant without fetching events or login identities.
        with self._admin_read():
            return True

    def accounts(self, *, query="", page=1, with_page=False):
        if type(page) is not int or page < 1 or type(query) is not str or len(query) > 120 or type(with_page) is not bool:
            raise ValueError("Invalid account search.")
        with self._admin_read() as session:
            current_class = current_study_class(member_business_time(session).membership_date)
            stmt = select(MemberAccountRecord.id, MemberAccountRecord.prefect_id, PersonRecord.name_zh,
                MemberAccountRecord.status, MemberAccountRecord.version, current_class).join(
                PersonRecord, PersonRecord.id == MemberAccountRecord.prefect_id)
            if query.strip():
                stmt = stmt.where(PersonRecord.name_zh.contains(query.strip(), autoescape=True))
            stmt = stmt.order_by(PersonRecord.name_zh, PersonRecord.id, MemberAccountRecord.id)
            if with_page:
                stmt, window = _page_window(session, stmt, page)
            else:
                if page > 2**31 - 1:
                    return []
                stmt = stmt.offset((page - 1) * _PAGE_SIZE).limit(_PAGE_SIZE)
            items = [dict(id=account, personId=person, name=name, status=status, version=version,
                          className=(current or "").strip())
                     for account, person, name, status, version, current in session.execute(stmt)]
            return {**window, "items": items} if with_page else items

    def account_events(self, target_id, *, page=1, kind=None, reference=None, through_sequence=None):
        if type(page) is not int or page < 1 or type(target_id) is not str or not 1 <= len(target_id) <= 36:
            raise ValueError("Choose an account and a positive history page.")
        if through_sequence is not None and (type(through_sequence) is not int or not 0 <= through_sequence <= 2**63-1):
            raise ValueError("Choose a valid last event to include.")
        with self._admin_read() as session:
            if session.scalar(select(MemberAccountRecord.id).where(MemberAccountRecord.id == target_id)) is None:
                raise WorkflowConflictError("The selected account is no longer available.")
            event = IdentitySecurityEventRecord
            stmt = select(event.sequence, event.created_at, event.kind, event.actor_account_id, event.command_id).where(
                event.target_account_id == target_id).order_by(event.created_at.desc(), event.sequence.desc())
            if kind:
                stmt = stmt.where(event.kind == kind)
            if reference:
                # Only a reference visible on a history row can identify a command.
                number = re.fullmatch(r"#?([1-9][0-9]{0,18})", reference)
                if number and int(number[1]) <= 2**63 - 1:
                    stmt = stmt.where(event.sequence == int(number[1]))
                elif _COMMAND_REFERENCE.fullmatch(reference):
                    stmt = stmt.where(event.command_id == reference)
                else:
                    stmt = stmt.where(false())
            filtered = stmt.order_by(None).subquery()
            latest = session.scalar(select(func.max(filtered.c.sequence))) or 0
            through = latest if through_sequence is None else min(through_sequence, latest)
            stmt, window = _page_window(session, stmt.where(event.sequence <= through), page)
            items = []
            for seq, created, kind, actor, command in session.execute(stmt):
                # A legacy account key need not be a generated UUID.
                actor_ref = actor if not actor or _ACCOUNT_ID.fullmatch(actor) else "ref-" + digest(actor)[:16]
                items.append(dict(sequence=seq, createdAt=created.isoformat(), kind=kind, actorId=actor_ref,
                                  commandId=command if _COMMAND_REFERENCE.fullmatch(command) else None))
            return {**window, "accountId": target_id, "items": items,
                    "throughSequence": through, "latestSequence": latest}

    @staticmethod
    def _pending_head_terms(session, account, logins):
        """Confirm the person behind an existing Head profile, including next year's handover."""
        if (account.account_kind != "member" or account.status != "active" or account.authority != "member"
                or not any(row.bound and row.enabled and row.verified_at for row in logins)):
            return []
        terms = session.scalars(select(TeamMembershipRecord).where(
            TeamMembershipRecord.person_id == account.prefect_id, TeamMembershipRecord.team_id == "study_prefects",
            TeamMembershipRecord.role_code == "head", TeamMembershipRecord.active.is_(True),
            TeamMembershipRecord.ends_before > member_business_time(session).membership_date)
            .order_by(TeamMembershipRecord.starts_on, TeamMembershipRecord.membership_id))
        return [{"id": term.membership_id, "version": term.membership_version, "year": term.year_start,
                 "start": term.starts_on.isoformat(), "end": term.ends_before.isoformat()} for term in terms]

    def account(self, target_id):
        with self._admin_read() as session:
            account = session.get(MemberAccountRecord, target_id)
            if account is None:
                raise WorkflowConflictError("Select an existing account.")
            person = session.get(PersonRecord, account.prefect_id)
            from nicegui_app.services.member_directory_guard import would_leave_head_gap
            logins = session.execute(select(LoginIdentityRecord, LoginTransferRecord.status).outerjoin(
                LoginTransferRecord, LoginTransferRecord.login_id == LoginIdentityRecord.id).where(
                LoginIdentityRecord.account_id == account.id).order_by(LoginIdentityRecord.id)).all()
            rows = [row for row, _ in logins]
            keep_access = (account.authority == "head" and account.status == "active"
                           and would_leave_head_gap(session, suspended={account.id}))
            return {"id": account.id, "personId": person.id, "name": person.name_zh,
                "status": account.status, "version": account.version, "requiresHandover": keep_access,
                "pendingHead": next(iter(self._pending_head_terms(session, account, rows)), None),
                "logins": [{"id": row.id, "email": row.email, "enabled": row.enabled,
                    "bound": row.bound, "verified": row.verified_at is not None,
                    "canEnable": row.bound and not row.enabled and transfer != "pending",
                    "canDisable": row.bound and row.enabled and (
                        not keep_access or self._another_verified_login(rows, row.id))}
                    for row, transfer in logins]}

    @staticmethod
    def _another_verified_login(logins, login_id):
        return any(row.id != login_id and row.enabled and row.bound and row.verified_at for row in logins)

    def _preview(self, session, principal, target_id, action, *, expected_version, login_id=None, email=None):
        actor = resolve_actor(session, principal, system_admin=True, require_team=False)
        target = session.get(MemberAccountRecord, target_id)
        if target is None or type(expected_version) is not int or target.version != expected_version:
            raise WorkflowConflictError("The account changed. Review it again.")
        if action not in {"suspend", "resume", "disable_login", "enable_login", "add_login", "confirm_head"}:
            raise ValueError("Select an explicit security action.")
        logins = session.scalars(select(LoginIdentityRecord).where(LoginIdentityRecord.account_id == target.id)
            .order_by(LoginIdentityRecord.id)).all()
        selected = next((row for row in logins if row.id == login_id and row.bound), None)
        if action in {"enable_login", "disable_login"} and selected is None:
            raise WorkflowConflictError("Select a currently bound login identity.")
        if action == "enable_login":
            from nicegui_app.services.login_transfer import pending_for
            if pending_for(session, selected):
                raise WorkflowConflictError("Cancel or complete the pending transfer before enabling this login.")
        normalized = new_login_email(email, issuer=actor.identity.issuer) if action == "add_login" else None
        if normalized is not None and session.scalar(select(LoginIdentityRecord.id).where(
                LoginIdentityRecord.email == normalized, LoginIdentityRecord.bound.is_(True))) is not None:
            raise WorkflowConflictError("This email is already bound; disabling login does not release it.")
        if normalized is not None and session.scalar(select(MemberEmailRecord.prefect_id).where(
                MemberEmailRecord.email == normalized, MemberEmailRecord.prefect_id != target.prefect_id)) is not None:
            raise WorkflowConflictError("This email is reserved for another person's first verified login.")
        if normalized is not None and session.scalar(select(TeacherReaderRecord.id).where(
                TeacherReaderRecord.email == normalized, TeacherReaderRecord.person_id != target.prefect_id)) is not None:
            raise WorkflowConflictError('This email is reserved for another prepared reader identity.')
        if action == "suspend" or (action == "disable_login" and not self._another_verified_login(logins, login_id)):
            from nicegui_app.services.member_directory_guard import preserve_last_head
            preserve_last_head(session, suspended={target.id})
        session_logins = []
        if action == "confirm_head":
            terms = self._pending_head_terms(session, target, logins)
            if not terms or actor.account.id == target.id:
                raise WorkflowConflictError("Check this person's verified account and Head membership.")
            session_logins = [row for row in logins if row.bound and row.enabled]
        elif action in {"suspend", "resume"} and target.status != ("suspended" if action == "suspend" else "active"):
            session_logins = [row for row in logins if row.bound and row.enabled]
        elif action in {"disable_login", "enable_login"} and selected.enabled != (action == "enable_login"):
            session_logins = [selected]
        proof = {"accountId": target.id, "personId": target.prefect_id, "version": target.version,
            "action": action, "loginId": login_id, "emailDigest": member_subject(normalized) if normalized else None,
            "identityVersions": [[row.id, row.version, row.bound, row.enabled] for row in logins],
            "sessionLoginIds": [row.id for row in session_logins],
            "actorEvidence": actor.evidence(), "membershipAndDutiesUnchanged": True}
        if action == "confirm_head":
            from nicegui_app.services.member_directory_guard import head_term_overlaps
            # Verifying this account covers every current and pre-arranged Head term.
            proof["headTerm"] = terms[0]
            proof["headTerms"] = terms
            proof["headOverlaps"] = head_term_overlaps(session, target.prefect_id, [
                (date.fromisoformat(term["start"]), date.fromisoformat(term["end"])) for term in terms])
        return {**proof, "fingerprint": digest(proof)}, actor, target, selected, normalized, session_logins

    def preview(self, target_id, action, **kwargs):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, principal, target_id, action, **kwargs)[0]

    def apply(self, target_id, action, *, expected_version, fingerprint, confirmed, command_id,
              login_id=None, email=None, reason=""):
        if confirmed is not True or type(reason) is not str or len(reason) > 2000:
            raise ValueError("Review and explicitly confirm the security impact.")
        principal = self.portal._guard()
        def perform(session):
            review, actor, target, selected, normalized, session_logins = self._preview(session, principal, target_id, action,
                expected_version=expected_version, login_id=login_id, email=email)
            if review["fingerprint"] != fingerprint:
                raise WorkflowConflictError("The security impact changed. Review the current state.")
            if action in {"suspend", "resume"}:
                target.status = "suspended" if action == "suspend" else "active"
            elif action == "confirm_head":
                target.authority = "head"
            elif action in {"disable_login", "enable_login"}:
                selected.enabled = action == "enable_login"
                selected.version += 1
            else:
                session.add(LoginIdentityRecord(account_id=target.id, email=normalized,
                    mailbox_subject=member_subject(normalized), issuer=actor.identity.issuer, command_id=command_id))
            session_effect = {"sessionLoginIds": review["sessionLoginIds"], "sessionVerificationNotBefore": None}
            if session_logins:
                # Advance on reopening as well: an issuer may have issued a
                # credential while the account or login was unavailable.
                cutoff = max(fresh_login_not_before(self.workflow._now()), *(row.valid_after for row in session_logins))
                for row in session_logins:
                    row.valid_after = cutoff
                    if row is not selected:
                        row.version += 1
                if action in {"resume", "enable_login", "confirm_head"}:
                    session_effect["sessionVerificationNotBefore"] = cutoff
            target.version += 1
            record_event(session, self.workflow, command_id=command_id, actor=actor, target=target, kind=action,
                evidence={"review": review, "reason": reason, "resultVersion": target.version, **session_effect})
            return {"accountId": target.id, "version": target.version, "action": action,
                "verificationRequired": action == "add_login", "notificationRecorded": True, **session_effect}
        return self.portal._observed_command("identity_security_changed", command_id,
            {"accountId": target_id, "action": action, "version": expected_version, "fingerprint": fingerprint,
             "loginId": login_id, "mailbox": member_subject(email) if email else None, "reason": reason},
            perform, system_admin=True)
