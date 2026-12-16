"""System-Administrator-owned, verified-identity published-roster readers."""
import json
from uuid import UUID, uuid4
from sqlalchemy import select, text
from nicegui_app.member_identity import new_login_email, normalize_member_email, member_subject
from nicegui_app.persistence.models import (TeacherReaderRecord, TeacherReaderRevisionRecord, PersonRecord,
    MemberAccountRecord, LoginIdentityRecord, MemberEmailRecord)
from nicegui_app.persistence.teacher_readers import validate_reader_history
from nicegui_app.teacher_reader_contract import FIELDS, OPERATION, SCHEMA, SCOPE, canonical, digest, checked_text, reader_receipt
from nicegui_app.services.member_authorization import fresh_login_not_before, resolve_actor
from nicegui_app.services.workflow_types import WorkflowConflictError


class TeacherRosterUnavailable(PermissionError):
    """The reader is authorized, but the selected roster is not currently readable."""


def validate(session):
    try:
        validate_reader_history(lambda sql: session.execute(text(sql)))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        raise WorkflowConflictError('Teacher-reader authority needs recovery review.') from error


def reader_login_current(session, reader, principal):
    """Call after validating the revision chain and the current active grant."""
    if reader.version < 3:
        return True  # First grant, with or without its initial account activation.
    revision = session.get(TeacherReaderRevisionRecord, (reader.id, reader.version))
    before = json.loads(revision.document)["before"]
    if before["account_id"] is None:
        return True  # No prior reader session for this account.
    # A regrant must not reactivate the previous session. A freshly signed
    # HTTP request does not imply a new login at the identity provider.
    local_check = session.info.get("synthetic_reader_reauthentication")
    if local_check is not None:
        return local_check(session, reader, principal)
    issued = principal.provider_token_issued_at
    return issued is not None and issued >= fresh_login_not_before(revision.created_at)


def state(row):
    return {name: getattr(row, name) for name in FIELDS} if row else None


def record(session, workflow, row, before, operation, payload, verified=None):
    session.add(TeacherReaderRevisionRecord(reader_id=row.id, version=row.version, command_id=row.command_id,
        document=canonical({'schema': SCHEMA, 'operation': operation, 'before': before, 'after': state(row),
            'payload': payload, 'verifiedIdentity': verified}), created_at=workflow._now()))


def pending_reader(session, principal):
    validate(session)
    return _pending_reader_lookup(session, principal)


def _pending_reader_lookup(session, principal):
    """Transaction-internal lookup, after complete pre-claim history validation."""
    return session.scalar(select(TeacherReaderRecord).where(
        TeacherReaderRecord.mailbox_subject == (principal.verified_mailbox or principal.subject),
        TeacherReaderRecord.issuer == (principal.identity_issuer or 'synthetic'),
        TeacherReaderRecord.account_id.is_(None), TeacherReaderRecord.active.is_(True)))


def activate_reader(portal, session, row, principal, command_id):
    before = state(row)
    if (not row.active or row.account_id is not None
            or row.mailbox_subject != (principal.verified_mailbox or principal.subject)
            or row.issuer != (principal.identity_issuer or 'synthetic')):
        raise PermissionError('This teacher-reader preparation cannot be activated.')
    # Prepared mailbox/name are not a verified account. Only this existing
    # gateway-verified activation transaction creates the account and login.
    account_id, login_id = str(uuid4()), str(uuid4())
    now = portal._workflow._now()
    session.add(MemberAccountRecord(id=account_id, prefect_id=row.person_id, subject=principal.subject,
        status='active', authority='member', account_kind='teacher_reader', version=1,
        verified_at=now, command_id=command_id))
    session.flush()
    session.add(LoginIdentityRecord(id=login_id, account_id=account_id, email=row.email,
        mailbox_subject=row.mailbox_subject, issuer=row.issuer,
        provider_subject=principal.identity_subject or principal.subject, subject=principal.subject,
        verified_at=now, command_id=command_id))
    row.account_id, row.version, row.command_id = account_id, row.version + 1, command_id
    record(session, portal._workflow, row, before, 'member_activated', {'actor': principal.subject},
        {'subject': principal.subject, 'issuer': row.issuer,
         'providerSubject': principal.identity_subject or principal.subject,
         'mailbox': principal.verified_mailbox or principal.subject, 'loginId': login_id})
    return {'status': 'active', **reader_receipt(state(row))}


class TeacherReaders:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def directory(self):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            resolve_actor(session, principal, system_admin=True, require_team=False)
            validate(session)
            return [{**state(row), 'name': person.name_zh} for row, person in session.execute(
                select(TeacherReaderRecord, PersonRecord).join(PersonRecord, PersonRecord.id == TeacherReaderRecord.person_id)
                .order_by(PersonRecord.name_zh, TeacherReaderRecord.id))]

    def _preview(self, session, principal, reader_id, *, expected_version, action, name, email,
                 target_account_id=None, reason):
        actor = resolve_actor(session, principal, system_admin=True, require_team=False)
        if type(reader_id) is not str or str(UUID(reader_id)) != reader_id:
            raise ValueError('Select an exact reader identity.')
        if type(expected_version) is not int or expected_version < 0 or action not in {'grant', 'revoke'}:
            raise ValueError('Select an explicit version-bound capability action.')
        name, reason = checked_text(name, 120), checked_text(reason, 1000, required=False)
        email = (new_login_email(email, issuer=actor.identity.issuer) if action == 'grant'
                 else normalize_member_email(email))
        current = session.get(TeacherReaderRecord, reader_id)
        if (current.version if current else 0) != expected_version:
            raise WorkflowConflictError('Reader authority changed; review the current record.')
        if current:
            person = session.get(PersonRecord, current.person_id)
            if (name != person.name_zh or email != current.email or target_account_id != current.account_id
                    or current.active == (action == 'grant')):
                raise WorkflowConflictError('Select the exact reader and a genuine grant or revocation.')
        else:
            if action != 'grant':
                raise WorkflowConflictError('There is no prepared reader to revoke.')
            if session.scalar(select(TeacherReaderRecord.id).where(TeacherReaderRecord.email == email)):
                raise WorkflowConflictError('This mailbox already has a reader preparation; select that record.')
            if target_account_id is None:
                if (session.scalar(select(LoginIdentityRecord.id).where(LoginIdentityRecord.email == email, LoginIdentityRecord.bound.is_(True)))
                        or session.scalar(select(MemberEmailRecord.prefect_id).where(MemberEmailRecord.email == email))):
                    raise WorkflowConflictError('Mailbox is already owned. Select its existing verified account explicitly.')
                if session.get(PersonRecord, 'reader-' + reader_id):
                    raise WorkflowConflictError('Reader person identity already exists.')
            else:
                account = session.get(MemberAccountRecord, target_account_id)
                login = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.account_id == target_account_id,
                    LoginIdentityRecord.email == email, LoginIdentityRecord.bound.is_(True), LoginIdentityRecord.enabled.is_(True),
                    LoginIdentityRecord.verified_at.is_not(None)))
                person = session.get(PersonRecord, account.prefect_id) if account else None
                if (account is None or account.status != 'active' or login is None or person.name_zh != name
                        or session.scalar(select(TeacherReaderRecord.id).where(TeacherReaderRecord.person_id == person.id))):
                    raise WorkflowConflictError('Select an exact active account and its verified bound mailbox.')
        review = {'readerId': reader_id, 'expectedVersion': expected_version, 'action': action, 'name': name,
            'email': email, 'targetAccountId': target_account_id, 'reason': reason,
            'actorEvidence': actor.evidence(), 'before': state(current)}
        return review, actor, current

    def preview(self, reader_id, **kwargs):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            validate(session)
            review, _, _ = self._preview(session, principal, reader_id, **kwargs)
            return {'review': review, 'fingerprint': digest(review), 'scope': SCOPE}

    def apply(self, *, review, fingerprint, confirmed, command_id):
        if type(review) is not dict or confirmed is not True or digest(review) != fingerprint:
            raise ValueError('Review and explicitly confirm the captured reader capability.')
        principal = self.portal._guard()
        def perform(session):
            observed, actor, row = self._preview(session, principal, review['readerId'],
                expected_version=review['expectedVersion'], action=review['action'], name=review['name'],
                email=review['email'], target_account_id=review['targetAccountId'], reason=review['reason'])
            if observed != review:
                raise WorkflowConflictError('Reader review or System Administrator authority changed.')
            before = state(row)
            if row is None:
                if review['targetAccountId'] is None:
                    person_id = 'reader-' + review['readerId']
                    session.add(PersonRecord(id=person_id, name_zh=review['name'], name_en=None, version=1,
                        created_at=self.workflow._now(), updated_at=self.workflow._now()))
                    session.flush()
                    issuer = actor.identity.issuer
                else:
                    account = session.get(MemberAccountRecord, review['targetAccountId'])
                    person_id = account.prefect_id
                    issuer = session.scalar(select(LoginIdentityRecord.issuer).where(
                        LoginIdentityRecord.account_id == account.id, LoginIdentityRecord.email == review['email'],
                        LoginIdentityRecord.bound.is_(True)))
                row = TeacherReaderRecord(id=review['readerId'], person_id=person_id, account_id=review['targetAccountId'],
                    email=review['email'], mailbox_subject=member_subject(review['email']), issuer=issuer,
                    active=True, version=1, command_id=command_id)
                session.add(row)
            else:
                row.active, row.version, row.command_id = review['action'] == 'grant', row.version + 1, command_id
            session.flush()
            payload = {'review': review, 'fingerprint': fingerprint, 'confirmed': True, 'actor': principal.subject}
            record(session, self.workflow, row, before, OPERATION, payload)
            return reader_receipt(state(row))
        return self.portal._observed_command(OPERATION, command_id,
            {'review': review, 'fingerprint': fingerprint, 'confirmed': True}, perform, system_admin=True,
            authorize_before_claim=lambda session: validate(session))

    def _reader(self, session, principal):
        validate(session)
        actor = resolve_actor(session, principal, require_team=False, allow_reader=True)
        reader = session.scalar(select(TeacherReaderRecord).where(TeacherReaderRecord.account_id == actor.account.id,
            TeacherReaderRecord.active.is_(True)))
        if (reader is None or reader.person_id != actor.person.id
                or not reader_login_current(session, reader, principal)):
            raise PermissionError('An explicit current published-roster reader grant and login are required.')
        return actor, reader

    def snapshot(self, *, identity=None):
        return self._read(identity=identity)

    def _read(self, *, identity=None, revision_only=False):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor, reader = self._reader(session, principal)
            # Canonical publication reader checks the selected source, command,
            # predecessor and current pointers inside this same transaction.
            from nicegui_app.services.member_home import _metadata
            metadata = _metadata(session)
            publications = self.workflow._current_publications(session)
            if {(value.identity.value, value.version, value.status) for value in publications} != {
                    (key, version, status) for key, version, _, _, status, _ in metadata}:
                raise WorkflowConflictError('Current publication evidence does not reconcile.')
            values = [item for item in publications if item.status == 'published']
            if identity is not None:
                if type(identity) is not str or not any(item.identity.value == identity for item in values):
                    raise TeacherRosterUnavailable('This current published roster is unavailable.')
                values = [item for item in values if item.identity.value == identity]
            projected = None if revision_only else [_published_projection(item) for item in values]
            version = digest({'actor': actor.evidence(), 'reader': state(reader),
                              'publications': [(key, version, status) for key, version, _, _, status, _ in metadata]})
            if revision_only:
                return {'readVersion': version}
            return {'contractVersion': 'teacher-published-rosters/1', 'readVersion': version,
                'readerId': reader.id, 'grantVersion': reader.version, 'name': actor.person.name_zh,
                'scope': SCOPE, 'publications': projected}

    def home_revision(self):
        return self._read(revision_only=True)


def _published_projection(publication):
    from nicegui_app.services.dated_document import dated_document
    from nicegui_app.services.roster_excel_reference import location_label
    presentation = dated_document(publication).presentation
    weekly = presentation.mode == "weekly"
    people = {person.id: person for person in publication.plan.people}
    # Explicit fields, no snapshot/plan/people directory/exception reasons or exports.
    return {'id': publication.identity.value, 'version': publication.version, 'status': 'published',
        'mode': presentation.mode, 'title': presentation.custom_title, 'weekStart': presentation.week_start.isoformat(),
        'days': [day.duty_date.isoformat() for day in presentation.days],
        'rows': [{'label': location_label(row.spec, weekly=weekly), 'business': row.spec.post.value, 'seatIndex': row.spec.slot_index, 'room': row.spec.room,
                  'serviceStart': row.spec.service_time[0], 'serviceEnd': row.spec.service_time[1],
                  'cells': [{'date': cell.duty_date.isoformat(), 'state': cell.state.value,
                             'name': people[cell.prefect_id].name if cell.prefect_id else None,
                             'className': people[cell.prefect_id].class_name if cell.prefect_id else None,
                             **({'context': {'label': location_label(cell.context, weekly=weekly), 'room': cell.context.room,
                                 'serviceStart': cell.context.service_time[0], 'serviceEnd': cell.context.service_time[1]}}
                                if cell.context is not None else {})}
                            for cell in row.cells]} for row in presentation.rows]}
