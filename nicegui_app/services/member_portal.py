"""Narrow identity-bound member use cases on the existing transaction owner.

No administrative workflow forwarding and no caller-selected person for own
reads. Only the trusted local setup route can add an authorized mailbox;
rebinding, privilege edits and suspension governance are deliberately absent.
"""
from dataclasses import asdict
from datetime import timedelta, timezone
import os
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import case, or_, select

from roster_core.command_identity import normalize_command_id
from roster_core.collaboration_policy import CollaborationPolicy, encode_policy
from roster_core.publication import decode_publication
from roster_core.member_availability import ordered_weekdays
from nicegui_app.access_context import AccessMode
from nicegui_app.member_identity import member_subject, valid_member_subject
from nicegui_app.persistence.models import (
    CollaborationPolicyCurrentRecord, CollaborationPolicyRecord, MemberAccountRecord,
    MemberEmailRecord, PrefectAvailabilityRecord, PublicationOccupancyRecord,
    PublicationRevisionRecord, ExchangeReservationRecord, MemberExchangeRecord,
    LoginIdentityRecord, PersonRecord, TeamMembershipRecord,
)
from nicegui_app.services.member_authorization import collaboration_policy, is_reader_only, login_credential_is_fresh, resolve_actor, member_business_time
from nicegui_app.services.operation_context import OperationActor, bind_operation_actor
from nicegui_app.services.workflow_types import WorkflowConflictError


from nicegui_app.services.study_work_scope import StudyWorkAccess, StudyWorkScope


def activation_review(offer):
    """Bind a screen to the action it offered, including any details shown for review."""
    if offer.get('bindingTransfer'):
        return 'transfer'
    if offer.get('readerPreparation'):
        return 'reader'
    registration, appointment = offer.get('registration'), offer.get('headAppointment')
    if registration and appointment:
        from nicegui_app.services.directory_import import digest
        return digest([registration['fingerprint'], appointment['fingerprint']])
    review = registration or appointment
    return review['fingerprint'] if review else 'member'


def activation_offer(session, principal, mailbox, *, year=None):
    """Use the same appointment for the initial account review and its commit."""
    from nicegui_app.services.member_registration import registration_offer
    from nicegui_app.services.directory_import import digest

    offer = registration_offer(session, mailbox, year=year)
    designated = principal.subject == os.getenv('SING_YIN_INITIAL_HEAD_SUBJECT', '')
    school_login = principal.identity_issuer not in (None, 'synthetic')
    if not offer or (not designated and not school_login):
        return offer
    today = member_business_time(session).membership_date
    appointment = session.execute(select(TeamMembershipRecord, PersonRecord.name_zh)
        .join(PersonRecord, PersonRecord.id == TeamMembershipRecord.person_id)
        .where(TeamMembershipRecord.person_id == mailbox.prefect_id,
               TeamMembershipRecord.team_id == 'study_prefects',
               TeamMembershipRecord.active.is_(True), TeamMembershipRecord.role_code == 'head',
               TeamMembershipRecord.ends_before > today)
        .order_by(TeamMembershipRecord.starts_on).limit(1)).first()
    # Without an incumbent, ordinary activation would leave nobody to correct a
    # mismatch between the designated school login and the directory appointment.
    if school_login and designated != (appointment is not None):
        from nicegui_app.services.member_directory_guard import has_current_head
        if not has_current_head(session, today):
            return {'status': 'unavailable', 'setupRequired': True}
    if not designated or appointment is None:
        return offer
    term, name = appointment
    active = term.starts_on <= today
    start, end = term.starts_on.isoformat(), (term.ends_before - timedelta(days=1)).isoformat()
    offer['headAppointment'] = dict(name=name, className=term.class_name, active=active, start=start, end=end,
        fingerprint=digest(['initial-head', principal.subject, mailbox.subject, mailbox.command_id,
                            term.person_id, term.membership_id, term.membership_version,
                            name, term.class_name, active, start, end]))
    return offer



class MemberPortal(StudyWorkAccess):
    def __init__(self, workflow, context, *, identity_guard):
        self._workflow = workflow
        self._context = context
        self._identity_guard = identity_guard
        self._study_scope = StudyWorkScope(workflow, context.principal)

    def _guard(self, *, setup=False):
        principal = self._context.principal
        self._identity_guard(principal)
        if setup:
            if principal.mode is not AccessMode.LOCAL_MAINTENANCE:
                raise PermissionError("Mailbox provisioning requires the trusted local operator.")
        elif (principal.mode is not AccessMode.MEMBER or not valid_member_subject(principal.subject)
                or os.getenv("MEMBER_ACCESS_ENABLED", "0") != "1"):
            raise PermissionError("Verified member access is not available.")
        return principal

    def _account(self, session, *, head=False):
        principal = self._guard()
        actor = resolve_actor(session, principal, head=head)
        return actor.account, actor.membership

    def availability_collections(self):
        from nicegui_app.services.member_availability_collections import MemberAvailabilityCollections
        return MemberAvailabilityCollections(self)

    def teacher_readers(self):
        from nicegui_app.services.teacher_readers import TeacherReaders
        return TeacherReaders(self)

    def attendance_exceptions(self):
        from nicegui_app.services.attendance_exceptions import AttendanceExceptions
        return AttendanceExceptions(self)

    def nonservice_corrections(self):
        from nicegui_app.services.nonservice_corrections import HeadNonserviceCorrections
        return HeadNonserviceCorrections(self)

    def data_lifecycle(self):
        from nicegui_app.services.data_lifecycle import DataLifecycle
        return DataLifecycle(self)

    def status(self):
        principal = self._guard()
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            identity = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == principal.subject))
            if identity is not None:
                from nicegui_app.services.login_transfer import pending_for, require_fresh_transfer
                if pending_for(session, identity):
                    try:
                        require_fresh_transfer(session, identity, principal)
                        return {"status": "eligible", "bindingTransfer": True}
                    except (PermissionError, WorkflowConflictError):
                        return {"status": "unavailable", "transferNeedsVerification": True}
                try:
                    actor = resolve_actor(session, principal, require_team=False, allow_reader=True)
                    account, person = actor.account, actor.person
                except PermissionError:
                    account = session.get(MemberAccountRecord, identity.account_id)
                    if (identity.bound and identity.enabled and identity.verified_at is not None
                            and identity.issuer == (principal.identity_issuer or "synthetic")
                            and (principal.identity_subject is None or identity.provider_subject == principal.identity_subject)
                            and account is not None and account.status == "active"
                            and not login_credential_is_fresh(identity, principal)):
                        return {"status": "unavailable", "loginNeedsVerification": True}
                    return {"status": "unavailable"}
                if is_reader_only(account, actor.membership):
                    return {"status": "reader", "name": person.name_zh}
                result = {"status": "active", "name": person.name_zh,
                    "head": actor.global_grant is not None}
                result["studyWorkYear"] = self._selected_study_year(session, actor)
                if actor.membership is None or not actor.membership.active:
                    result["membershipActive"] = False
                from nicegui_app.persistence.models import TeacherReaderRecord
                reader = session.scalar(select(TeacherReaderRecord).where(
                    TeacherReaderRecord.account_id == account.id, TeacherReaderRecord.active.is_(True)))
                if reader is not None:
                    from nicegui_app.services.teacher_readers import reader_login_current, validate
                    validate(session)
                    if reader_login_current(session, reader, principal):
                        result['publishedRosterReader'] = True
                return result
            from nicegui_app.services.teacher_readers import pending_reader
            if pending_reader(session, principal) is not None:
                return {"status": "eligible", "readerPreparation": True}
            pending = session.scalar(select(LoginIdentityRecord).join(MemberAccountRecord,
                MemberAccountRecord.id == LoginIdentityRecord.account_id).where(
                LoginIdentityRecord.mailbox_subject == (principal.verified_mailbox or principal.subject),
                LoginIdentityRecord.issuer == (principal.identity_issuer or "synthetic"),
                LoginIdentityRecord.bound.is_(True), LoginIdentityRecord.enabled.is_(True),
                LoginIdentityRecord.verified_at.is_(None), MemberAccountRecord.status == "active"))
            if pending is not None:
                if not login_credential_is_fresh(pending, principal):
                    return {"status": "unavailable", "loginNeedsVerification": True}
                return {"status": "eligible"}
            mailbox = session.scalar(select(MemberEmailRecord).where(MemberEmailRecord.subject == (principal.verified_mailbox or principal.subject)))
            offer = activation_offer(session, principal, mailbox)
            if offer and 'registration' in offer:
                from nicegui_app.persistence.models import (
                    AvailabilityCollectionCurrentRecord as Current, AvailabilityCollectionRevisionRecord as Revision,
                )
                details = offer['registration']
                details['openForm'] = session.scalar(select(Current.collection_id).join(Revision).where(
                    Current.team_id == 'study_prefects', Current.year_start == details['yearStart'],
                    Revision.is_open.is_(True)))
            return offer or {"status": "unmatched"}

    def _setup_actions(self):
        from nicegui_app.services.member_setup import MemberSetup
        return MemberSetup(self)

    def security(self):
        from nicegui_app.services.member_security import MemberSecurity
        return MemberSecurity(self)

    def identity_correction(self):
        from nicegui_app.services.identity_correction import IdentityCorrection
        return IdentityCorrection(self)

    def system_deadlines(self):
        from nicegui_app.services.system_deadlines import SystemDeadlines
        return SystemDeadlines(self)

    def system_obligations(self):
        from nicegui_app.services.system_obligations import SystemObligations
        return SystemObligations(self)

    def system_occupancy(self):
        from nicegui_app.services.system_occupancy import SystemOccupancy
        return SystemOccupancy(self)

    def phase_b(self):
        from nicegui_app.services.phase_b import PhaseB
        return PhaseB(self)

    def departures(self):
        from nicegui_app.services.member_departures import MemberDepartures
        return MemberDepartures(self)

    def roster_email(self):
        from nicegui_app.services.roster_email import RosterEmail
        return RosterEmail(self)

    def notification_delivery(self):
        from nicegui_app.services.notification_delivery import NotificationDelivery
        return NotificationDelivery(self)

    def memberships(self):
        from nicegui_app.services.team_memberships import TeamMemberships
        return TeamMemberships(self)

    def support(self):
        from nicegui_app.services.member_support import MemberSupport
        return MemberSupport(self)

    def roster_workspace(self):
        """The fixed own-team Head surface; never an administrative adapter."""
        from nicegui_app.services.head_roster_workspace import HeadRosterWorkspace
        return HeadRosterWorkspace(self)

    def _head_roster_call(self, callback, *, command_id=None, publication=False, policy_reference=None, registration=None,
                          operations=None, target=None, children=None):
        """Fixed roster entry only; retain the real Member identity in all owners."""
        from nicegui_app.services.operation_context import bind_head_roster
        from nicegui_app.services.command_outcome import CommandOutcome
        from nicegui_app.services.dated_command_outcome import _DatedCommandOutcome
        principal = self._guard()
        command = normalize_command_id(command_id) if command_id is not None else None
        actor = OperationActor(principal.mode.value, principal.subject, self._context.request_reference, command)
        outcome = CommandOutcome() if publication else _DatedCommandOutcome()
        def authorize(session):
            from nicegui_app.services.operation_context import current_operation_actor
            if current_operation_actor() != actor:
                raise PermissionError('The Head operation differs from its captured principal context.')
            self._guard()
            current, year = self._study_head(session)
            if target is not None:
                target(session, year)
            if policy_reference is not None:
                from nicegui_app.persistence.models import SchoolYearPolicyCurrentRecord, OperationCommandRecord
                pointer = session.get(SchoolYearPolicyCurrentRecord, policy_reference[0])
                if session.get(OperationCommandRecord, command) is None and (pointer is None or pointer.revision != policy_reference[1]):
                    raise WorkflowConflictError('Opening policy changed; review it again before generation.')
            return {**current.evidence(), 'teamId': 'study_prefects', 'yearStart': year,
                    'role': 'system_administrator' if self._study_scope.selection else 'head'}
        with bind_operation_actor(actor), bind_head_roster(self._workflow, authorize, outcome,
                registration=registration, operations=operations, children=children):
            try:
                with self._workflow._session() as session:
                    self._workflow._begin_consistent_read(session)
                    authorize(session)
                return callback()
            except Exception as error:
                if command is not None:
                    error._command_outcome = outcome
                raise

    def head_roster_policy(self, year_start):
        return self.roster_workspace().policy_current(year_start)

    def head_export_document(self,identity,*,expected_version):
        from nicegui_app.services.head_roster_exports import capture
        return capture(self,identity,expected_version)

    def head_issue_export(self,document,file):
        from nicegui_app.services.head_roster_exports import issue
        return issue(self,document,file)

    def head_authorize_export(self,authority):
        from nicegui_app.services.head_report_exports import HeadReportDownloadAuthority, authorize as authorize_report
        if type(authority) is HeadReportDownloadAuthority:
            return authorize_report(self, authority)
        from nicegui_app.services.head_roster_exports import authorize
        return authorize(self,authority)

    def head_published_rosters(self, *, page=1, identity=None):
        """Current published rosters in the selected Head workspace and academic year."""
        if type(page) is not int or not 1<=page<=1000:
            raise ValueError('Select a valid publication page.')
        if identity is not None:
            from roster_core.publication import PublicationId
            PublicationId(identity)
        def read():
            from sqlalchemy import and_, func
            from nicegui_app.persistence.models import DatedDraftRevisionRecord, PublicationCurrentRecord
            from nicegui_app.services.study_exception_scope import duty_sources_in_year
            from roster_core.schedule_draft import draft_kind
            from roster_core.publication import PublicationId
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                _, year = self._study_head(session)
                _, in_scope = duty_sources_in_year(year)
                pointer, revision, draft = PublicationCurrentRecord, PublicationRevisionRecord, DatedDraftRevisionRecord
                query = (select(pointer.schedule_id)
                         .join(revision, and_(revision.schedule_id == pointer.schedule_id, revision.version == pointer.version))
                         .join(draft, and_(draft.schedule_id == revision.source_draft_id, draft.version == revision.source_draft_version))
                         .where(pointer.schedule_id.in_(in_scope),
                                func.json_extract(revision.document, '$.status') == 'published'))
                if identity is not None:
                    query = query.where(pointer.schedule_id == identity)
                ids = session.scalars(query.order_by(draft.week_start.desc(), pointer.schedule_id)
                                      .offset((page-1)*20).limit(21)).all()
                values=[self._workflow._read_publication(session,PublicationId(value)) for value in ids[:20]]
                return dict(items=[dict(identity=v.identity.value,version=v.version,
                    week=v.plan.schedule.dates[0].isoformat(), kind=draft_kind(v.plan), dayCount=len(v.plan.schedule.dates),
                    title=v.plan.custom.title if v.plan.custom is not None else None)
                    for v in values],page=page,hasNext=len(ids)>20)
        return self._head_roster_call(read)

    def head_registration_candidates(self, identity, source, *, expected_version):
        from roster_core.publication import PublicationId
        return self.roster_workspace().publication_candidate_review(PublicationId(identity), source,
                                                                  expected_version=expected_version)

    def head_registration_preview(self, identity, *, expected_version, kind, source, replacement=None, target=None):
        from roster_core.publication import PublicationId
        from nicegui_app.services.publication_transfer import head_registration_review
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                current=self._workflow._read_publication(session,PublicationId(identity))
                if type(expected_version) is not int or current.version!=expected_version:
                    raise WorkflowConflictError('The publication changed; review the current version.')
                review = head_registration_review(self._workflow,session,current,actor=self._context.principal.subject,
                    kind=kind,source=source,replacement=replacement,target=target)
                if self.study_scope_token:
                    review = {**review, 'workspaceSelection': self.study_scope_token}
                return review
        return self._head_roster_call(read, operations=(), target=self.roster_workspace()._target(publication=PublicationId(identity)))

    def head_register_agreement(self, review, *, command_id):
        from roster_core.publication import PublicationId
        from nicegui_app.services.publication_transfer import captured_registration,registration_seat,HEAD_REGISTRATION_REASON
        from nicegui_app.services.command_outcome import CommandOutcome
        try:
            if not isinstance(review, dict) or review.get('workspaceSelection') != self.study_scope_token:
                raise PermissionError('Review the registration in the selected workspace.')
            intent = {key: value for key, value in review.items() if key != 'workspaceSelection'}
            captured=captured_registration(intent,self._guard().subject)
        except Exception as error:
            error._command_outcome=CommandOutcome('not_started')
            raise
        changes={registration_seat(key):person for key,person in captured['after']}
        return self._head_roster_call(lambda:self._workflow.correct_publication(PublicationId(captured['identity']),
            changes,expected_version=captured['version'],command_id=command_id,reason=HEAD_REGISTRATION_REASON),
            command_id=command_id,publication=True,registration=captured,
            target=self.roster_workspace()._target(publication=PublicationId(captured["identity"]),
                                                  version=captured["version"]))

    def head_registration_result(self, command_id):
        from nicegui_app.persistence.models import AuditEventRecord
        command_id=normalize_command_id(command_id)
        def read():
            import json
            from nicegui_app.services.publication_transfer import HEAD_REGISTRATION_BASIS
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                rows=session.scalars(select(AuditEventRecord).where(AuditEventRecord.command_id==command_id,
                    AuditEventRecord.event_type=='publication_corrected')).all()
                if not rows:return None
                if (len(rows)!=1 or rows[0].actor_mode!='member' or rows[0].actor_subject!=self._context.principal.subject
                        or json.loads(rows[0].metadata_json).get('headRegistration',{}).get('basis')!=HEAD_REGISTRATION_BASIS):
                    raise PermissionError('This is not your Head registration command.')
            return self._workflow.publication_command_result(command_id=command_id)
        return self._head_roster_call(read, operations=(), target=self.roster_workspace()._target(command=command_id))

    def head_roster_draft(self, draft_id):
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                return self._workflow._read_dated_draft(session, draft_id)
        return self._head_roster_call(read, operations=(), target=self.roster_workspace()._target(draft=draft_id))

    def trial_head_saved_drafts(self):
        """Trial-copy read connection; retain the normal Head authority check."""
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                return tuple(row for row in self._workflow._dated_summaries(session)
                    if row.publication_id is None)
        return self._head_roster_call(read)

    def head_roster_publication(self, identity):
        from roster_core.publication import PublicationId
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                return self._workflow._read_publication(session, PublicationId(identity))
        return self._head_roster_call(read, operations=(), target=self.roster_workspace()._target(publication=PublicationId(identity)))

    def head_generate_roster(self, year_start, policy_revision, week_start, *, confirmed, command_id, closed_dates=()):
        from roster_policy.configurable import ScheduleExceptions
        if confirmed is not True:
            raise ValueError('Confirm the exact opening policy and dates before generation.')
        if type(closed_dates) is not tuple:
            raise ValueError('Capture the exact closed dates before generation.')
        return self._head_roster_call(lambda: self._workflow.create_dated_weekly_draft(
            year_start, policy_revision, week_start, command_id=command_id,
            exceptions=ScheduleExceptions(closed_dates=closed_dates)), command_id=command_id,
            policy_reference=(year_start, policy_revision),
            target=self.roster_workspace()._target(year=year_start, dates=(week_start, week_start + timedelta(days=4))))

    def head_publish_roster(self, draft_id, *, expected_draft_version, confirmed, command_id):
        if confirmed is not True:
            raise ValueError('Review and explicitly confirm this draft version before publishing.')
        return self._head_roster_call(lambda: self._workflow.publish_dated_draft(draft_id,
            expected_draft_version=expected_draft_version, command_id=command_id), command_id=command_id, publication=True,
            target=self.roster_workspace()._publication_target(draft_id))

    def head_roster_command_result(self, command_id, *, publication=False):
        from nicegui_app.persistence.models import AuditEventRecord
        command_id = normalize_command_id(command_id)
        if type(publication) is not bool:
            raise ValueError('Select the captured command kind explicitly.')
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                audit = session.scalars(select(AuditEventRecord).where(AuditEventRecord.command_id == command_id,
                    AuditEventRecord.event_type == ('publication_published' if publication else 'dated_draft_created'))).all()
                if not audit:
                    return None
                if len(audit) != 1 or audit[0].actor_mode != 'member' or audit[0].actor_subject != self._context.principal.subject:
                    raise WorkflowConflictError('This is not the captured Head roster command.')
            reader = self._workflow.publication_command_result if publication else self._workflow.dated_draft_command_result
            return reader(command_id=command_id)
        return self._head_roster_call(read, operations=(), target=self.roster_workspace()._target(command=command_id))

    def login_transfer(self):
        from nicegui_app.services.login_transfer import LoginTransfer
        return LoginTransfer(self)

    def setup_directory(self, *, query="", page=1, state="unmapped"):
        return self._setup_actions().directory(query=query, page=page, state=state)

    def setup_person(self, prefect_id):
        return self._setup_actions().person(prefect_id)

    def preview_member_email(self, prefect_id, email, *, expected_version):
        return self._setup_actions().preview(prefect_id, email, expected_version=expected_version)

    def save_member_email(self, prefect_id, email, *, expected_version, preview_fingerprint, confirmed, command_id):
        return self._setup_actions().save(prefect_id, email, expected_version=expected_version,
            preview_fingerprint=preview_fingerprint, confirmed=confirmed, command_id=command_id)

    def provision_email(self, prefect_id, email, *, expected_version, command_id, preview_fingerprint=None):
        from nicegui_app.services.member_setup import inspect_mapping, setup_email
        email = setup_email(self._guard(setup=True), email)
        command_id = normalize_command_id(command_id)
        subject = member_subject(email)
        def action(session):
            review = inspect_mapping(session, prefect_id, email, expected_version=expected_version)
            if preview_fingerprint is not None and preview_fingerprint != review["fingerprint"]:
                raise WorkflowConflictError("The reviewed mapping changed. Review it again before saving.")
            session.add(MemberEmailRecord(prefect_id=prefect_id, email=email, subject=subject, command_id=command_id))
            return {"provisioned": True}
        # The command fingerprint binds private input without storing plaintext email in receipts/audit.
        payload = {"person": prefect_id, "subject": subject, "version": expected_version}
        if preview_fingerprint is not None:
            payload["reviewFingerprint"] = preview_fingerprint
        return self._observed_command("member_email_provisioned", command_id,
            payload, action, setup=True)

    def activate(self, *, command_id, expected_registration=None):
        principal = self._guard()
        command_id = normalize_command_id(command_id)

        def require_review(current):
            if expected_registration is not None and current != expected_registration:
                raise WorkflowConflictError('Check the current registration before activation.')

        def action(session):
            existing = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == principal.subject))
            if existing is not None:
                from nicegui_app.services.login_transfer import pending_for, complete
                if pending_for(session, existing):
                    require_review('transfer')
                    return complete(self, session, existing, principal, command_id)
                actor = resolve_actor(session, principal, require_team=False, allow_reader=True)
                return {"status": "active", "accountId": actor.account.id}
            from nicegui_app.services.teacher_readers import _pending_reader_lookup, activate_reader
            prepared = _pending_reader_lookup(session, principal)
            if prepared is not None:
                require_review('reader')
                return activate_reader(self, session, prepared, principal, command_id,
                                       {**payload, 'actor': principal.subject})
            pending = session.scalar(select(LoginIdentityRecord).where(
                LoginIdentityRecord.mailbox_subject == (principal.verified_mailbox or principal.subject),
                LoginIdentityRecord.issuer == (principal.identity_issuer or "synthetic"),
                LoginIdentityRecord.bound.is_(True)))
            if pending is not None:
                require_review('member')
                account = session.get(MemberAccountRecord, pending.account_id)
                if (not pending.enabled or pending.verified_at is not None or account is None or account.status != "active"
                        or not login_credential_is_fresh(pending, principal)):
                    raise PermissionError("This identity cannot be activated.")
                pending.subject = principal.subject
                pending.provider_subject = principal.identity_subject or principal.subject
                pending.verified_at = self._workflow._now()
                pending.version += 1
                return {"status": "active", "accountId": account.id}
            mailbox = session.scalar(select(MemberEmailRecord).where(MemberEmailRecord.subject == (principal.verified_mailbox or principal.subject)))
            offer = activation_offer(session, principal, mailbox)
            if offer is None:
                raise PermissionError("This verified identity cannot activate membership.")
            if offer.get('setupRequired'):
                raise WorkflowConflictError('Check the initial appointment and school sign-in before activation.')
            require_review(activation_review(offer))
            authority = "head" if "headAppointment" in offer else "member"
            identity = str(uuid4())
            session.add(MemberAccountRecord(id=identity, prefect_id=mailbox.prefect_id, subject=principal.subject,
                status="active", authority=authority, version=1, verified_at=self._workflow._now(), command_id=command_id))
            session.flush()
            session.add(LoginIdentityRecord(account_id=identity, email=mailbox.email, mailbox_subject=mailbox.subject,
                issuer=principal.identity_issuer or "synthetic", provider_subject=principal.identity_subject or principal.subject,
                subject=principal.subject, verified_at=self._workflow._now(), command_id=command_id))
            return {"status": "active", "accountId": identity}
        from nicegui_app.services.teacher_readers import validate as validate_reader_history
        payload = {} if expected_registration is None else {"registration": expected_registration}
        return self._observed_command("member_activated", command_id, payload, action, activation=True,
            authorize_before_claim=validate_reader_history)

    def my_availability(self):
        self._guard()
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            _, person = self._account(session)
            days = ordered_weekdays(session.scalars(select(PrefectAvailabilityRecord.day).where(
                PrefectAvailabilityRecord.membership_id == person.membership_id)).all())
            from nicegui_app.services.questionnaire_availability import scheduling_status
            questionnaire = scheduling_status(session, person.membership_id)
            from nicegui_app.services.effective_availability import scheduling_states
            state = scheduling_states(session, [person.membership_id])[person.membership_id]
            return {"version": person.version, "days": days,
                **({"schedulingPaused": True} if state["paused"] else {}),
                **({'questionnaire': questionnaire} if questionnaire['managed'] else {})}

    def _availability_actions(self):
        from nicegui_app.services.member_availability import MemberAvailability
        return MemberAvailability(self)

    def preview_availability(self, desired, *, expected_version):
        return self._availability_actions().preview(desired, expected_version=expected_version)

    def availability_calendar(self, start, end, *, rule_profile="weekly"):
        return self._availability_actions().calendar(start, end, rule_profile=rule_profile)

    def availability_post_options(self):
        return self._availability_actions().post_options()

    def release_duty_restriction(self, request_id, *, expected_version, command_id):
        return self._availability_actions().release_restriction(request_id,
            expected_version=expected_version, command_id=command_id)

    def preview_dated_availability(self, start, end, weekdays, *, allowed, expected_version, rule_profile="weekly", restriction=None):
        return self._availability_actions().preview_dated(start, end, weekdays, allowed=allowed,
            expected_version=expected_version, rule_profile=rule_profile, restriction=restriction)

    def save_dated_availability(self, start, end, weekdays, *, allowed, expected_version, reason, command_id, rule_profile="weekly", restriction=None):
        return self._availability_actions().submit_dated(start, end, weekdays, allowed=allowed,
            expected_version=expected_version, reason=reason, command_id=command_id, rule_profile=rule_profile, restriction=restriction)

    def save_availability(self, desired, *, expected_version, reason, command_id):
        return self._availability_actions().submit(desired, expected_version=expected_version, reason=reason, command_id=command_id)

    def my_availability_requests(self):
        return self._availability_actions().requests()

    def head_availability_requests(self):
        return self._availability_actions().requests(head=True)

    def my_availability_request_page(self, *, page=1):
        return self._availability_actions().request_page(page=page)

    def head_availability_request_page(self, *, page=1, status="pending"):
        return self._availability_actions().request_page(page=page, head=True, status=status)

    def head_availability_request(self, request_id):
        return self._availability_actions().head_request(request_id)

    def head_availability_people(self, *, query="", page=1, paused_only=False):
        return self._availability_actions().head_people(query=query, page=page, paused_only=paused_only)

    def head_person_availability(self, person_id):
        return self._availability_actions().head_person(person_id)

    def set_head_scheduling_paused(self, person_id, *, membership_id, expected_revision, paused, command_id):
        return self._availability_actions().set_scheduling_paused(person_id,
            membership_id=membership_id, expected_revision=expected_revision, paused=paused, command_id=command_id)

    def preview_head_dated_batch(self, person_ids, start, end, weekdays, **options):
        return self._availability_actions().preview_head_dated_batch(person_ids,start,end,weekdays,**options)

    def save_head_dated_batch(self, person_ids, start, end, weekdays, **options):
        return self._availability_actions().save_head_dated_batch(person_ids,start,end,weekdays,**options)

    def preview_head_availability(self, person_id, desired, *, expected_version):
        return self._availability_actions().preview_maintenance(person_id, desired, expected_version=expected_version)

    def head_availability_resolution_candidates(self, person_id, desired, assignment, *, expected_version):
        return self._availability_actions().maintenance_candidates(person_id, desired, assignment, expected_version=expected_version)

    def preview_head_availability_coordination(self, person_id, desired, resolutions, *, expected_version, command_id):
        return self._availability_actions().maintenance_coordination_preview(person_id, desired, resolutions,
            expected_version=expected_version, command_id=command_id)

    def save_head_availability(self, person_id, desired, *, expected_version, reason, published_action, preview_fingerprint, command_id, resolutions=None):
        return self._availability_actions().maintain(person_id, desired, expected_version=expected_version,
            reason=reason, published_action=published_action, preview_fingerprint=preview_fingerprint, command_id=command_id, resolutions=resolutions)

    def preview_availability_decision(self, request_id, *, expected_version):
        return self._availability_actions().decision_preview(request_id, expected_version=expected_version)

    def availability_resolution_candidates(self, request_id, assignment, *, expected_version):
        return self._availability_actions().resolution_candidates(request_id, assignment, expected_version=expected_version)

    def preview_availability_coordination(self, request_id, resolutions, *, expected_version):
        return self._availability_actions().coordination_preview(request_id, resolutions, expected_version=expected_version)

    def decide_availability(self, request_id, *, expected_version, approve, reason, published_action, preview_fingerprint, command_id, resolutions=None):
        return self._availability_actions().decide(request_id, expected_version=expected_version, approve=approve,
            reason=reason, published_action=published_action, preview_fingerprint=preview_fingerprint, command_id=command_id, resolutions=resolutions)

    def withdraw_availability(self, request_id, *, expected_version, command_id):
        return self._availability_actions().withdraw(request_id, expected_version=expected_version, command_id=command_id)

    def home_snapshot(self):
        from nicegui_app.services.member_home import read_home
        return read_home(self)

    def duty_month(self, month):
        from nicegui_app.services.member_home import read_month
        return read_month(self, month)

    def publication_duties(self, schedule_ids, *, include_roster=False):
        return self._publication_data(schedule_ids, include_roster=include_roster, landing=False)

    def publication_landing(self, schedule_id):
        return self._publication_data([schedule_id], include_roster=True, landing=True)[schedule_id]

    def home_with_notice(self, schedule_id):
        from nicegui_app.services.member_home import read_home
        from roster_core.publication import PublicationRead

        # Only exact document decodes survive the first read. The second read
        # resolves the actor and checks notice history and current duties afresh.
        documents = PublicationRead(landing=schedule_id)
        snapshot = read_home(self, documents=documents)
        try:
            notice = self._publication_data([schedule_id], include_roster=True, landing=True,
                                            documents=documents)[schedule_id]
        except PermissionError:
            raise
        except Exception:
            notice = {"status": "failed"}
        return snapshot, notice

    def _publication_data(self, schedule_ids, *, include_roster, landing, documents=None):
        from nicegui_app.services.member_home import project_publication_duties
        from nicegui_app.services.member_notifications import publication_notice_contexts
        self._guard()
        if (type(include_roster) is not bool or type(schedule_ids) not in (list, tuple) or not 1 <= len(schedule_ids) <= 20
                or any(type(identity) is not str or len(identity) > 64 for identity in schedule_ids)):
            raise ValueError("Choose up to one inbox page of roster references.")
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            actor = resolve_actor(session, self._guard(), require_team=False)
            from roster_core.publication import PublicationRead
            if documents is None:
                documents = PublicationRead()
            contexts = publication_notice_contexts(session, documents=documents, schedules=schedule_ids)
            return project_publication_duties(self._workflow, session, actor, set(schedule_ids),
                                               contexts, documents=documents, include_roster=include_roster,
                                               landing=landing)

    def home_revision(self):
        from nicegui_app.services.member_home import read_home
        return read_home(self, revision_only=True)

    def my_duties(self):
        self._guard()
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            resolved = resolve_actor(session, self._guard(), require_team=False)
            account, person = resolved.account, resolved.person
            _, policy = self._policy(session)
            today = self._workflow._now().replace(tzinfo=timezone.utc).astimezone(ZoneInfo(policy.timezone)).date() if policy.timezone else None
            ordering = (PublicationOccupancyRecord.duty_date.desc(), PublicationOccupancyRecord.schedule_id)
            if today is not None:
                upcoming = PublicationOccupancyRecord.duty_date >= today
                ordering = (case((upcoming, 0), else_=1),
                    case((upcoming, PublicationOccupancyRecord.duty_date), else_=None), *ordering)
            rows = session.execute(select(PublicationOccupancyRecord, PublicationRevisionRecord.document).join(
                PublicationRevisionRecord,
                (PublicationRevisionRecord.schedule_id == PublicationOccupancyRecord.schedule_id)
                & (PublicationRevisionRecord.version == PublicationOccupancyRecord.version))
                .where(PublicationOccupancyRecord.person_id == person.id)
                .order_by(*ordering)
                .limit(50)).all()
            result = []
            documents = {}
            from nicegui_app.persistence.member_exchanges import ACTIVE
            claims = {(claim.schedule_id, claim.duty_date, claim.business, claim.seat_index):
                {"requestId": request.id, "status": request.status, "needsRecheck": request.needs_recheck}
                for claim, request in session.execute(select(ExchangeReservationRecord, MemberExchangeRecord).join(
                    MemberExchangeRecord, MemberExchangeRecord.id == ExchangeReservationRecord.request_id).where(
                    ExchangeReservationRecord.schedule_id.in_({occupied.schedule_id for occupied, _ in rows}),
                    MemberExchangeRecord.status.in_(ACTIVE), or_(MemberExchangeRecord.applicant_id == account.id,
                        MemberExchangeRecord.recipient_id == account.id)))}
            for occupied, encoded in rows:
                source_key = occupied.schedule_id, occupied.version
                if source_key not in documents:
                    documents[source_key] = decode_publication(encoded)
                publication = documents[source_key]
                cell = next((cell for cell in publication.plan.cells if cell.key.duty_date == occupied.duty_date
                    and cell.key.business.value == occupied.business and cell.key.seat_index == occupied.seat_index), None)
                if publication.status != "published" or cell is None or cell.prefect_id != person.id:
                    raise WorkflowConflictError("The effective duty index needs recovery review.")
                from roster_policy.configurable import row_for_seat
                from nicegui_app.services.dated_document import service_display_fields
                row = row_for_seat(publication.plan.schedule, cell.key)
                result.append({"scheduleId": occupied.schedule_id, "version": occupied.version,
                    "seat": cell.key.value, "date": occupied.duty_date.isoformat(), "post": occupied.business,
                    "room": row.room, "serviceStart": row.service.start, "serviceEnd": row.service.end,
                    **service_display_fields(publication.plan, cell.key),
                    "occupancyException": any(grant.anchor.seat == cell.key for grant in publication.plan.occupancy_exceptions),
                    "assignmentException": any(grant.anchor.seat == cell.key for grant in publication.plan.assignment_exceptions),
                    "reservation": claims.get((occupied.schedule_id, occupied.duty_date, occupied.business, occupied.seat_index))})
            from nicegui_app.persistence.member_weekday_consent import validate_stored_weekday_consents
            from nicegui_app.persistence.member_retention import validate_stored_retentions
            validate_stored_weekday_consents(session, tuple(documents.values()))
            validate_stored_retentions(session, tuple(documents.values()))
            from nicegui_app.persistence.occupancy_proofs import validate_stored
            validate_stored(session, tuple(documents.values()))
            from nicegui_app.services.phase_b import own_duty_status
            return tuple(own_duty_status(session, person.id, result, now=self._workflow._now(),
                                         publications=documents.values()))

    def _exchange_actions(self):
        from nicegui_app.services.member_exchanges import MemberExchanges
        return MemberExchanges(self)

    def _reciprocal_actions(self):
        from nicegui_app.services.member_reciprocal import MemberReciprocal
        return MemberReciprocal(self)

    def _one_way_cover_actions(self):
        from nicegui_app.services.member_one_way_cover import MemberOneWayCover
        return MemberOneWayCover(self)

    def one_way_cover_choices(self, identity, source, *, query="", page=1):
        return self._one_way_cover_actions().choices(identity, source, query=query, page=page)

    def preview_one_way_cover(self, identity, source, recipient_id, *, expected_version):
        return self._one_way_cover_actions().preview(identity, source, recipient_id, expected_version=expected_version)

    def submit_one_way_cover(self, identity, source, recipient_id, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id):
        return self._one_way_cover_actions().submit(identity, source, recipient_id, expected_version=expected_version,
            preview_fingerprint=preview_fingerprint, request_reason=request_reason, confirmed=confirmed, command_id=command_id)

    def reciprocal_choices(self, identity, source, *, query="", page=1):
        return self._reciprocal_actions().choices(identity, source, query=query, page=page)

    def preview_reciprocal_cover(self, identity, source, recipient_id, terms, *, expected_version):
        return self._reciprocal_actions().preview(identity, source, recipient_id, terms, expected_version=expected_version)

    def submit_reciprocal_cover(self, identity, source, recipient_id, terms, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id):
        return self._reciprocal_actions().submit(identity, source, recipient_id, terms, expected_version=expected_version,
            preview_fingerprint=preview_fingerprint, request_reason=request_reason, confirmed=confirmed, command_id=command_id)

    def reciprocal_obligations(self, *, page=1, head=False):
        return self._reciprocal_actions().obligations(page=page, head=head)

    def reciprocal_obligation(self, identity, *, head=False):
        return self._reciprocal_actions().obligation(identity, head=head)

    def preview_exchange_reversal(self, identity, *, expected_version):
        from nicegui_app.services.member_reversals import MemberReversals
        return MemberReversals(self).preview(identity, expected_version=expected_version)

    def submit_exchange_reversal(self, identity, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id, one_off_confirmed=False):
        from nicegui_app.services.member_reversals import MemberReversals
        return MemberReversals(self).submit(identity, expected_version=expected_version, preview_fingerprint=preview_fingerprint,
            request_reason=request_reason, confirmed=confirmed, command_id=command_id, one_off_confirmed=one_off_confirmed)

    def preview_reciprocal_waiver(self, identity, *, expected_version):
        from nicegui_app.services.reciprocal_waiver import ReciprocalWaivers
        return ReciprocalWaivers(self).preview(identity, expected_version=expected_version)

    def submit_reciprocal_waiver(self, identity, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id):
        from nicegui_app.services.reciprocal_waiver import ReciprocalWaivers
        return ReciprocalWaivers(self).submit(identity, expected_version=expected_version, preview_fingerprint=preview_fingerprint,
            request_reason=request_reason, confirmed=confirmed, command_id=command_id)

    def correct_reciprocal_obligation(self, identity, *, expected_version, action, reason, confirmed, command_id):
        from nicegui_app.services.reciprocal_settlement import ReciprocalSettlement
        return ReciprocalSettlement(self).correct(identity, expected_version=expected_version, action=action,
            reason_text=reason, confirmed=confirmed, command_id=command_id)

    def _return_actions(self):
        from nicegui_app.services.member_returns import MemberReturns
        return MemberReturns(self)

    def return_candidates(self, identity, *, page=1):
        return self._return_actions().candidates(identity, page=page)

    def return_planning(self, identity, *, page=1, head=False):
        from nicegui_app.services.member_return_planning import MemberReturnPlanning
        return MemberReturnPlanning(self).page(identity, page=page, head=head)

    def preview_planned_return(self, identity, draft_id, source, *, expected_obligation_version, expected_draft_version):
        from nicegui_app.services.member_return_planning import MemberReturnPlanning
        return MemberReturnPlanning(self).preview_intent(identity, draft_id, source,
            expected_obligation_version=expected_obligation_version, expected_draft_version=expected_draft_version)

    def submit_planned_return(self, identity, draft_id, source, *, expected_obligation_version, expected_draft_version,
                              preview_fingerprint, request_reason, confirmed, command_id):
        from nicegui_app.services.member_draft_returns import MemberDraftReturns
        return MemberDraftReturns(self).submit_intent(identity, draft_id, source, expected_obligation_version=expected_obligation_version,
            expected_draft_version=expected_draft_version, preview_fingerprint=preview_fingerprint,
            request_reason=request_reason, confirmed=confirmed, command_id=command_id)

    def preview_return_confirmation(self, identity, *, expected_version):
        from nicegui_app.services.member_return_confirmation import MemberReturnConfirmation
        return MemberReturnConfirmation(self).preview(identity, expected_version=expected_version)

    def submit_return_confirmation(self, identity, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id):
        from nicegui_app.services.member_return_confirmation import MemberReturnConfirmation
        return MemberReturnConfirmation(self).submit(identity, expected_version=expected_version,
            preview_fingerprint=preview_fingerprint, request_reason=request_reason, confirmed=confirmed, command_id=command_id)

    def preview_return(self, identity, schedule, source, *, expected_obligation_version, expected_publication_version):
        return self._return_actions().preview(identity, schedule, source, expected_obligation_version=expected_obligation_version,
            expected_publication_version=expected_publication_version)

    def submit_return(self, identity, schedule, source, *, expected_obligation_version, expected_publication_version,
                      preview_fingerprint, request_reason, confirmed, command_id):
        return self._return_actions().submit(identity, schedule, source, expected_obligation_version=expected_obligation_version,
            expected_publication_version=expected_publication_version, preview_fingerprint=preview_fingerprint,
            request_reason=request_reason, confirmed=confirmed, command_id=command_id)

    def exchange_choices(self, identity, source, *, expected_version=None):
        return self._exchange_actions().choices(identity, source, expected_version=expected_version)

    def preview_exchange(self, identity, source, target, *, expected_version):
        return self._exchange_actions().preview(identity, source, target, expected_version=expected_version)

    def submit_exchange(self, identity, source, target, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id, one_off_confirmed=False):
        return self._exchange_actions().submit(identity, source, target, expected_version=expected_version,
            preview_fingerprint=preview_fingerprint, request_reason=request_reason, confirmed=confirmed, command_id=command_id, one_off_confirmed=one_off_confirmed)

    def exchange_requests(self, *, page=1, head=False, review_only=False, phase="", group=""):
        return self._exchange_actions().page(page=page, head=head, review_only=review_only, phase=phase, group=group)

    def exchange_request(self, identity, *, head=False):
        return self._exchange_actions().detail(identity, head=head)

    def prepare_exchange_reminder(self, identity):
        from nicegui_app.services.member_communications import prepare_reminder
        return prepare_reminder(self, identity)

    def help_context(self, *, include_preference_scope=False):
        """Only current reader roles, not security records or new authority."""
        principal = self._guard()
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            actor = resolve_actor(session, principal, require_team=False, allow_reader=True)
            membership = actor.membership if actor.membership and actor.membership.active else None
            grants = {"teamHead": actor.global_grant is not None,
                      "systemAdministrator": actor.global_grant is not None,
                      "studyWorkYear": self._selected_study_year(session, actor)}
            if grants["teamHead"]:
                grants["headMembershipYear"] = membership.year_start
            if is_reader_only(actor.account, membership):
                grants["readerOnly"] = True
            if include_preference_scope:
                # Used only on the server, from the same authorized read as the menu.
                grants["preferenceOwner"] = (actor.account.id,
                    membership.team_id if membership else None, membership.year_start if membership else None,
                    membership.role_code if membership else actor.account.account_kind,
                    grants["teamHead"], grants["systemAdministrator"])
                if grants["studyWorkYear"] is not None:
                    grants["preferenceOwner"] += ("study_prefects", grants["studyWorkYear"])
            return grants

    def profile_settings(self):
        from nicegui_app.services.member_profile_settings import MemberProfileSettings
        return MemberProfileSettings(self)

    def act_on_exchange(self, identity, *, expected_version, action, proposal_digest, confirmed, decision_reason="", command_id, one_off_confirmed=False, draft_review=None):
        return self._exchange_actions().act(identity, expected_version=expected_version, action=action,
            proposal_digest=proposal_digest, confirmed=confirmed, decision_reason=decision_reason, command_id=command_id,
            one_off_confirmed=one_off_confirmed, draft_review=draft_review)

    def my_notifications(self):
        return self._exchange_actions().notifications()

    def _notification_actions(self):
        from nicegui_app.services.member_notifications import MemberNotifications
        return MemberNotifications(self)

    def notification_page(self, *, page=1, unread=False, view=None, with_current_duties=False, order="latest",
                          show_duty_reminders=True):
        return self._notification_actions().page(page=page, unread=unread, view=view, with_current_duties=with_current_duties,
            order=order, show_duty_reminders=show_duty_reminders)

    def next_notification_action(self, **position):
        return self._notification_actions().next_action(**position)

    def notification_unread_count(self):
        return self._notification_actions().unread_count()

    def mark_notifications_read(self, notifications, *, command_id):
        return self._notification_actions().mark_read(notifications, command_id=command_id)

    def change_notification_state(self, notifications, *, action, command_id):
        return self._notification_actions().change(notifications, action=action, command_id=command_id)

    @staticmethod
    def _policy(session):
        return collaboration_policy(session)

    def readiness(self):
        self._guard()
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            self._account(session)
            revision, policy = self._policy(session)
            return {"revision": revision, "timezone": policy.timezone, "exchange": policy.missing_for("exchange"),
                "stopAtOrdinaryCutoff": policy.pending_boundary == "STOP_FOR_RECONFIRMATION",
                "reciprocal": policy.missing_for("reciprocal"),
                "oneWayCover": policy.missing_for("one_way_cover"),
                "temporaryAvailability": policy.missing_for("availability_temporary"),
                "referenceTime": self._workflow._now().replace(tzinfo=timezone.utc).astimezone(ZoneInfo(policy.timezone)).isoformat() if policy.timezone else None}

    def head_policy(self):
        self._guard()
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            self._study_head(session)
            clock = member_business_time(session)
            return {"revision": clock.policy_revision, "policy": asdict(clock.policy)}

    def head_work_queue(self):
        from nicegui_app.services.member_exchanges import head_exchange_totals
        self._guard()
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            _, year = self._study_head(session)
            reviews, application = head_exchange_totals(session, year)
            availability = self._availability_actions().head_pending_count(session, year)
            return {"reviews": reviews, "application": application, "availability": availability}

    def policy_migration_requests(self, *, page=1):
        from nicegui_app.services.member_review_migration import MemberReviewMigration
        return MemberReviewMigration(self).page(page=page)

    def preview_policy_migration(self, requests, *, expected_revision):
        from nicegui_app.services.member_review_migration import MemberReviewMigration
        return MemberReviewMigration(self).preview(requests, expected_revision=expected_revision)

    def apply_policy_migration(self, requests, *, expected_revision, reason, confirmed, command_id):
        from nicegui_app.services.member_review_migration import MemberReviewMigration
        return MemberReviewMigration(self).apply(requests, expected_revision=expected_revision,
            migration_reason=reason, confirmed=confirmed, command_id=command_id)

    def save_head_policy(self, policy: CollaborationPolicy, *, expected_revision, command_id):
        self._guard()
        command_id = normalize_command_id(command_id)
        document = encode_policy(policy)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("A reviewed policy revision is required.")
        def action(session):
            actor, _ = self._study_head(session)
            account = actor.account
            clock = member_business_time(session)
            revision = clock.policy_revision
            if revision != expected_revision:
                raise WorkflowConflictError("The policy changed; review the current revision.")
            from nicegui_app.services.member_directory_guard import preserve_head_timezone
            preserve_head_timezone(session, clock.utc_now, clock.membership_date, policy.timezone)
            session.add(CollaborationPolicyRecord(revision=revision + 1, document=document,
                actor_id=account.id, command_id=command_id, created_at=self._workflow._now()))
            session.flush()
            pointer = session.get(CollaborationPolicyCurrentRecord, 1)
            if pointer is None:
                session.add(CollaborationPolicyCurrentRecord(id=1, revision=revision + 1))
            else:
                pointer.revision = revision + 1
            return {"revision": revision + 1, "affects": "new_submissions_only"}
        return self._observed_command("collaboration_policy_saved", command_id,
            {"expectedRevision": expected_revision, "document": document}, action, study_head=True)

    def _observed_command(self, *args, **kwargs):
        """Expose only evidence attested by the existing command transaction owner."""
        from nicegui_app.services.command_outcome import CommandOutcome
        outcome = CommandOutcome()
        try:
            return self._command(*args, **kwargs, _outcome=outcome)
        except Exception as error:
            # Keep the original exception and traceback; never infer from its class.
            error._command_outcome = outcome
            raise

    def _command(self, operation, command_id, payload, action, *, setup=False, head=False, activation=False,
                 after_recorded=None, recovery_children=None, system_admin=False, account_only=False, _outcome=None,
                 authorize_before_claim=None, reader_capability=None, study_head=False):
        principal = self._guard(setup=setup)
        command_id = normalize_command_id(command_id)
        if study_head and (setup or activation or head or system_admin or account_only or reader_capability):
            raise ValueError("Choose a single authority for the Study operation.")
        def command_actor(session):
            if study_head:
                return self._study_head(session)[0]
            return resolve_actor(session, principal, head=head, system_admin=system_admin,
                require_team=not (system_admin or account_only or reader_capability),
                allow_reader=reader_capability is not None)
        if reader_capability is not None:
            from nicegui_app.attendance_contract import CAPABILITY, WRITE_OPERATIONS
            if (reader_capability != CAPABILITY or operation not in WRITE_OPERATIONS
                    or setup or activation or head or system_admin or account_only):
                raise PermissionError('Reader writes are limited to explicit attendance operations.')
        # Reject stale privileges before acquiring a maintenance lease; repeat in the write transaction.
        if not setup and not activation:
            with self._workflow._session() as session:
                command_actor(session)
                if reader_capability is not None:
                    from nicegui_app.services.attendance_exceptions import authorize_reader
                    authorize_reader(session, principal)
        payload = {**payload, "actor": principal.subject}
        actor = OperationActor(principal.mode.value, principal.subject, self._context.request_reference, command_id)
        rolled_back_error = None
        with bind_operation_actor(actor), self._workflow.maintenance.serialized_operation():
            with self._workflow._session() as session:
                self._workflow._begin_serialized_write(session)
                self._guard(setup=setup)
                if not setup and not activation:
                    resolved = command_actor(session)
                    if reader_capability is not None:
                        from nicegui_app.services.attendance_exceptions import authorize_reader
                        authorize_reader(session, principal)
                if activation:
                    existing = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == principal.subject))
                    if existing is not None:
                        from nicegui_app.services.login_transfer import pending_for, require_fresh_transfer
                        if pending_for(session, existing):
                            require_fresh_transfer(session, existing, principal)
                        else:
                            resolve_actor(session, principal, require_team=False, allow_reader=True)
                if authorize_before_claim is not None:
                    authorize_before_claim(session)
                if _outcome is not None:
                    _outcome.evidence = "unknown"
                record, receipt = self._workflow._claim_operation_command(session,
                    operation_type=operation, command_id=command_id, payload=payload)
                backup_version = record.backup_policy_version
                initial_backup = "not_required" if backup_version == 2 else "pending"
                replayed = receipt is not None
                if replayed and study_head:
                    from nicegui_app.persistence.models import AuditEventRecord
                    import json
                    previous = receipt.get("actorEvidence", {})
                    current = resolved.evidence()
                    basis = "globalGrantVersion" if self._study_scope.selection else "membershipId"
                    if any(previous.get(key) != current[key] for key in ("accountId", "identityId", "personId", basis)):
                        raise PermissionError("The original receipt belongs to a different Study operator.")
                    audit = session.scalar(select(AuditEventRecord).where(AuditEventRecord.command_id == command_id,
                        AuditEventRecord.event_type == operation))
                    authority = json.loads(audit.metadata_json).get("headAuthority") if audit else None
                    if authority or self._study_scope.selection:
                        self.roster_workspace()._target(command=command_id)(session, self._study_year(session))
                if replayed and activation:
                    account = resolve_actor(session, principal, require_team=False, allow_reader=True).account
                    if receipt.get("accountId") != account.id:
                        raise WorkflowConflictError("The activation receipt no longer matches the bound account.")
                if replayed and _outcome is not None:
                    # A replay is presentation evidence only after its existing
                    # account-binding check has accepted the stored receipt.
                    _outcome.committed(receipt, command_id, replayed=True,
                        backup_status=initial_backup, backup_policy_version=backup_version)
                commit_started = False
                try:
                    if receipt is None:
                        self._workflow._assert_business_write_admitted(operation)
                        receipt = action(session)
                        if not setup and not activation:
                            receipt = {**receipt, "actorEvidence": resolved.evidence()}
                        audit = {"commandId": command_id}
                        if study_head:
                            audit["headAuthority"] = {**resolved.evidence(), "teamId": "study_prefects",
                                "role": "system_administrator" if self._study_scope.selection else "head",
                                "yearStart": self._study_year(session)}
                        self._workflow._audit(session, operation, None, audit)
                        self._workflow._commit_operation_command(session, record=record, result=receipt, roster_week_id=None)
                        if after_recorded is not None:
                            # Internal composition remains in the caller's transaction.
                            after_recorded(session, receipt)
                    commit_started = True
                    session.commit()
                    if _outcome is not None:
                        _outcome.committed(receipt, command_id, replayed=replayed,
                            backup_status=initial_backup, backup_policy_version=backup_version)
                except Exception as error:
                    if _outcome is None or replayed or commit_started:
                        raise
                    session.rollback()
                    # Do not attest rollback until session and lease exits also succeed.
                    rolled_back_error = error
            if rolled_back_error is None:
                try:
                    disposition = self._workflow._settle_command_backup(command_id)
                    if recovery_children is not None:
                        with self._workflow._session() as session:
                            self._workflow._begin_consistent_read(session)
                            commands = recovery_children(session, receipt)
                        if commands:
                            self._workflow._settle_child_backups(disposition, commands)
                    status = disposition.status
                except Exception:
                    if backup_version != 1:
                        raise
                    # Committed business result survives delivery/recovery failure.
                    status = "pending"
                if _outcome is not None:
                    _outcome.committed(receipt, command_id, replayed=replayed, backup_status=status,
                        backup_policy_version=backup_version)
                from roster_core.command_backup_policy import receipt_fields
                result = {**receipt, "commandId": command_id,
                    **receipt_fields(backup_version, status), "replayed": replayed}
        if rolled_back_error is not None:
            _outcome.evidence = "not_committed"
            raise rolled_back_error
        return result
