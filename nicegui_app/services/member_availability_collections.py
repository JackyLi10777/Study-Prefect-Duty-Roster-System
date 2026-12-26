"""Annual questionnaires on the existing Member command/read owners."""
from uuid import uuid4
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
import hashlib
import sqlite3

from sqlalchemy import select, text, and_, or_, func, case

from roster_core.command_identity import normalize_command_id
from nicegui_app.persistence.models import (
    AvailabilityCollectionRevisionRecord as CollectionRevision,
    AvailabilityCollectionCurrentRecord as CollectionCurrent,
    AvailabilityResponseRevisionRecord as ResponseRevision,
    AvailabilityResponseCurrentRecord as ResponseCurrent,
    AvailabilityApplicationRecord,
    PersonRecord, PersonMergeRecord, TeamMembershipRecord, MemberAccountRecord, LoginIdentityRecord, MemberEmailRecord,
    OperationCommandRecord, BackupObligationRecord, AvailabilityReductionRecord,
)
from nicegui_app.services.availability_collection_types import CollectionContext, IdentitySnapshot, SubmitIntent, DEFINITION_VERSION, collection_id, positive_version
from nicegui_app.services.directory_identity import membership_on, school_year_fields
from nicegui_app.services.member_authorization import member_business_time, resolve_actor
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.persistence.availability_collections import canonical


@dataclass(frozen=True)
class BackupCommandEvidence:
    command_id: str
    operation_type: str
    fingerprint: str
    canonical_result: str
    canonical_revision: str
    canonical_application: str | None = None
    canonical_changes: str = '[]'


@dataclass(frozen=True)
class BackupCheck:
    status: str
    reason: str


@dataclass(frozen=True)
class CollectionActor:
    actor: object
    membership: object
    collection: CollectionContext

    def identity(self):
        return IdentitySnapshot(self.actor.person.id, self.actor.person.version,
            self.membership.membership_id, self.membership.membership_version,
            self.actor.person.name_zh, self.membership.class_name)


def selected_membership(session, context, person_id):
    person = session.get(PersonRecord, person_id)
    merged = session.get(PersonMergeRecord, person_id)
    member = session.scalar(select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == person_id,
        TeamMembershipRecord.team_id == 'study_prefects', TeamMembershipRecord.year_start == context.year_start))
    if (person is None or merged and merged.active or member is None or not member.active
            or not date(context.year_start, 9, 1) <= member.starts_on < member.ends_before <= date(context.year_start + 1, 9, 1)):
        raise PermissionError('No authorized appointment exists for this collection.')
    return person, member


def _respondent_context(session, context, person_id):
    """An appointment can be prepared early. Its end only closes new responses."""
    _, member = selected_membership(session, context, person_id)
    ended = member_business_time(session).membership_date >= member.ends_before
    if ended and context.is_open:
        context = replace(context, is_open=False)
    return member, context, ended


def _on_collection_list(context, today):
    # Next year's appointments may answer early. Departures take effect at the start of ends_before.
    m = TeamMembershipRecord
    return and_(m.active.is_(True), m.starts_on >= date(context.year_start, 9, 1),
        m.ends_before <= date(context.year_start + 1, 9, 1), m.starts_on < m.ends_before, m.ends_before > today,
        or_(PersonMergeRecord.source_id.is_(None), PersonMergeRecord.active.is_(False)))


class MemberAvailabilityCollections:
    def __init__(self, portal):
        self.portal = portal
        self.workflow = portal._workflow

    def _context(self, session, identifier):
        collection_id(identifier)
        pointer = session.get(CollectionCurrent, identifier)
        row = session.get(CollectionRevision, (identifier, pointer.current_version)) if pointer else None
        if row is None:
            raise PermissionError('This collection is unavailable.')
        return CollectionContext(identifier, row.version, row.year_start, row.is_open)

    def _head_context(self, session, identifier):
        actor, year = self.portal._study_head(session)
        context = self._context(session, identifier)
        pointer = session.get(CollectionCurrent, identifier)
        if pointer.team_id != 'study_prefects' or context.year_start != year:
            raise PermissionError('This collection is outside the selected Study school year.')
        return actor, context

    def recheck_head_access(self, identifier, index_year=None):
        """Re-read the current appointment after a slow read and before displaying private data."""
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            if identifier is not None:
                self._head_context(session, identifier)
            elif self.portal._study_head(session)[1] != index_year:
                raise PermissionError('The school year changed.')
            return True

    def create_collection(self, year_start, *, command_id):
        # A generated ID belongs to the new action, never to the retry fingerprint.
        CollectionContext(str(uuid4()), 1, year_start, False)
        command_id = normalize_command_id(command_id)
        principal = self.portal._guard()
        payload = {'yearStart': year_start}

        def authorize(session):
            actor, year = self.portal._study_head(session)
            if year != year_start:
                raise PermissionError('Choose the selected Study school year.')
            return actor

        def action(session):
            actor = authorize(session)
            if session.scalar(select(CollectionCurrent).where(
                    CollectionCurrent.team_id == 'study_prefects', CollectionCurrent.year_start == year_start)):
                raise WorkflowConflictError('A collection already exists for this school year.')
            identifier = str(uuid4())
            row = CollectionRevision(collection_id=identifier, version=1, team_id='study_prefects',
                year_start=year_start, is_open=False, definition_version=DEFINITION_VERSION, limit_codepoints=1000,
                actor_account_id=actor.account.id, actor_subject=principal.subject,
                intent_evidence=canonical(payload), command_id=command_id, created_at=self.workflow._now())
            session.add(row)
            session.flush()
            session.add(CollectionCurrent(collection_id=identifier, current_version=1, team_id=row.team_id, year_start=year_start))
            return {'collectionId': identifier, 'collectionVersion': 1, 'isOpen': False, 'yearStart': year_start}

        from nicegui_app.services.command_outcome import CommandOutcome
        outcome = CommandOutcome()
        try:
            return self.portal._command('availability_collection_created', command_id, payload, action,
                study_head=True, authorize_before_claim=authorize, _outcome=outcome)
        except Exception as error:
            error._command_outcome = outcome
            raise

    def set_collection_open(self, identifier, *, expected_version, is_open, command_id):
        collection_id(identifier)
        positive_version(expected_version)
        if type(is_open) is not bool:
            raise ValueError('An explicit open state is required.')
        principal = self.portal._guard()
        command_id = normalize_command_id(command_id)
        payload = {'collectionId': identifier, 'expectedVersion': expected_version, 'isOpen': is_open}

        def authorize(session):
            self._head_context(session, identifier)
            if is_open:
                from nicegui_app.persistence.data_lifecycle_models import QuestionnaireContentTombstoneRecord
                if session.scalar(select(QuestionnaireContentTombstoneRecord.collection_id).where(
                        QuestionnaireContentTombstoneRecord.collection_id==identifier).limit(1)):
                    raise WorkflowConflictError('A collection with disposed content cannot be reopened.')

        def action(session):
            actor, context = self._head_context(session, identifier)
            if context.version != expected_version:
                raise WorkflowConflictError('The collection changed; reload its current version.')
            session.add(CollectionRevision(collection_id=identifier, version=expected_version + 1,
                team_id='study_prefects', year_start=context.year_start, is_open=is_open,
                definition_version=DEFINITION_VERSION, limit_codepoints=1000,
                actor_account_id=actor.account.id, actor_subject=principal.subject,
                intent_evidence=canonical(payload), command_id=command_id, created_at=self.workflow._now()))
            session.flush()
            session.get(CollectionCurrent, identifier).current_version = expected_version + 1
            return {'collectionId': identifier, 'collectionVersion': expected_version + 1,
                'isOpen': is_open, 'yearStart': context.year_start}

        from nicegui_app.services.command_outcome import CommandOutcome
        outcome = CommandOutcome()
        try:
            return self.portal._command('availability_collection_open_changed', command_id, payload, action,
                study_head=True, _outcome=outcome, authorize_before_claim=authorize)
        except Exception as error:
            error._command_outcome = outcome
            raise

    def _authorize(self, session, identifier, *, allow_closed=True):
        principal = self.portal._guard()
        actor = resolve_actor(session, principal, require_team=False)
        context = self._context(session, identifier)
        member, context, _ = _respondent_context(session, context, actor.person.id)
        if not allow_closed and not context.is_open:
            raise WorkflowConflictError('This collection is closed.')
        return CollectionActor(actor, member, context)

    def _candidate(self, session, *, year=None):
        """Server-resolved identity; preparation alone is never activation."""
        principal = self.portal._guard()
        identity = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == principal.subject))
        if identity is not None:
            from nicegui_app.services.login_transfer import pending_for, require_fresh_transfer
            if pending_for(session, identity):
                _, target = require_fresh_transfer(session, identity, principal)
                return session.get(PersonRecord, target.prefect_id), 'transfer', identity
            actor = resolve_actor(session, principal, require_team=False)
            return actor.person, 'active', identity
        mailbox_subject = principal.verified_mailbox or principal.subject
        pending = session.scalar(select(LoginIdentityRecord).where(
            LoginIdentityRecord.mailbox_subject == mailbox_subject,
            LoginIdentityRecord.issuer == (principal.identity_issuer or 'synthetic'), LoginIdentityRecord.bound.is_(True)))
        if pending is not None:
            from nicegui_app.services.member_authorization import login_credential_is_fresh
            account = session.get(MemberAccountRecord, pending.account_id)
            if (not pending.enabled or pending.verified_at is not None or account is None or account.status != 'active'
                    or pending.subject is not None
                    or pending.provider_subject is not None and pending.provider_subject != (principal.identity_subject or principal.subject)
                    or not login_credential_is_fresh(pending, principal)):
                raise PermissionError('This prepared login is unavailable.')
            return session.get(PersonRecord, account.prefect_id), 'pending', pending
        mailbox = session.scalar(select(MemberEmailRecord).where(MemberEmailRecord.subject == mailbox_subject))
        if mailbox is None or session.scalar(select(MemberAccountRecord.id).where(MemberAccountRecord.prefect_id == mailbox.prefect_id)):
            raise PermissionError('This verified identity has no eligible first binding.')
        # An existing bound mailbox must use its controlled login workflow.
        if session.scalar(select(LoginIdentityRecord.id).where(LoginIdentityRecord.mailbox_subject == mailbox_subject,
                LoginIdentityRecord.bound.is_(True))):
            raise PermissionError('A controlled login binding already exists.')
        # The yearless lookup in own_collections only identifies a candidate.
        person = session.get(PersonRecord, mailbox.prefect_id)
        if year is not None:
            from nicegui_app.services.member_portal import activation_offer
            offer = activation_offer(session, principal, mailbox, year=year)
            if not offer or offer.get('setupRequired'):
                raise PermissionError('No registration for this school year.')
            if 'headAppointment' in offer:
                return person, 'head_review', offer
        return person, 'mailbox', mailbox

    def own_collections(self):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            try:
                person, state, _ = self._candidate(session)
            except PermissionError:
                return ()
            result = []
            year = school_year_fields(member_business_time(session).membership_date)['year_start']
            for pointer in session.scalars(select(CollectionCurrent).order_by(
                    (CollectionCurrent.year_start == year).desc(), CollectionCurrent.year_start.desc())):
                context = self._context(session, pointer.collection_id)
                try:
                    if state == 'mailbox':
                        self._candidate(session, year=context.year_start)
                    _, context, _ = _respondent_context(session, context, person.id)
                except PermissionError:
                    continue
                result.append(context)
            return tuple(result)

    def entry(self, identifier):
        try:
            self.portal._guard()
            with self.workflow._session() as session:
                self.workflow._begin_consistent_read(session)
                context = self._context(session, identifier)
                person, state, binding = self._candidate(session, year=context.year_start)
                member, context, ended = _respondent_context(session, context, person.id)
                identity = IdentitySnapshot(person.id, person.version, member.membership_id, member.membership_version,
                    person.name_zh, member.class_name)
                view = {'state': 'activation_required' if state != 'active' else 'ready' if context.is_open else 'closed',
                    'collection': context.to_transport(), 'identity': identity.to_transport()}
                if state == 'head_review':
                    view['activationReview'] = binding
                if state == 'active':
                    view['response'] = self._response(session, identifier, person.id)
                    if ended:
                        from nicegui_app.services.questionnaire_availability import managed_collection
                        view['appointmentEnded'] = True
                        current = membership_on(session, person.id, on=member_business_time(session).membership_date)
                        if current is not None and current.active:
                            form = managed_collection(session, current)
                            if form and form.collection_id != identifier:
                                view['currentCollectionId'] = form.collection_id
                return view
        except (PermissionError, WorkflowConflictError, ValueError):
            return {'state': 'denied', 'code': 'unavailable'}

    load = entry

    def _response(self, session, identifier, person_id):
        from nicegui_app.persistence.availability_collections import DAYS
        from nicegui_app.services.questionnaire_availability import latest_application, application_output
        pointer = session.get(ResponseCurrent, (identifier, person_id))
        if pointer is None:
            return None
        row = session.get(ResponseRevision, (identifier, person_id, pointer.revision))
        if row is None:
            raise WorkflowConflictError('The saved response is unavailable.')
        if row.content_state=='erased':
            from nicegui_app.persistence.data_lifecycle import response_proof
            response_proof(session.connection().connection.driver_connection,
                {column.name:getattr(row,column.name) for column in row.__table__.columns})
            return {'collectionId':identifier,'personId':person_id,'membershipId':row.membership_id,
                'revision':row.revision,'collectionVersion':row.collection_version,'definitionVersion':row.definition_version,
                'displayName':None,'className':None,'answerKind':'erased','weekdays':[],
                'explanation':None,'firstEver':None,'receivedAt':row.created_at.isoformat(),
                'needsClarification':False,'application':application_output(latest_application(session,row)) if row.application_required else None,
                'contentDisposition':'LOGICALLY_ERASED','allCopiesPurged':False}
        return {'collectionId': identifier, 'personId': person_id, 'membershipId': row.membership_id,
            'revision': row.revision, 'collectionVersion': row.collection_version, 'definitionVersion': row.definition_version,
            'displayName': row.name_snapshot, 'className': row.class_snapshot, 'answerKind': row.answer_kind,
            'weekdays': [d for i, d in enumerate(DAYS) if row.weekday_mask & (1 << i)],
            'explanation': row.explanation, 'firstEver': row.first_ever, 'receivedAt': row.created_at.isoformat(),
            'needsClarification': row.answer_kind == 'none_available',
            'application': application_output(latest_application(session, row)) if row.application_required else None}

    def activate(self, identifier, *, expected_collection_version, expected_person_version, expected_membership_version,
                 command_id, expected_person_id=None, expected_membership_id=None):
        collection_id(identifier)
        for value in (expected_collection_version, expected_person_version, expected_membership_version):
            positive_version(value)
        principal = self.portal._guard()
        command_id = normalize_command_id(command_id)
        payload = {'collectionId': identifier, 'expectedCollectionVersion': expected_collection_version,
            'expectedPersonVersion': expected_person_version, 'expectedMembershipVersion': expected_membership_version}
        if expected_person_id is not None or expected_membership_id is not None:
            payload.update(expectedPersonId=expected_person_id, expectedMembershipId=expected_membership_id)

        def eligible(session):
            context = self._context(session, identifier)
            person, state, binding = self._candidate(session, year=context.year_start)
            if state == 'head_review':
                raise WorkflowConflictError('Check the Head appointment before activating this account.')
            person, member = selected_membership(session, context, person.id)
            if 'expectedPersonId' in payload and (person.id, member.membership_id) != (
                    expected_person_id, expected_membership_id):
                raise WorkflowConflictError('Check your current name and class before activation.')
            return context, person, member, state, binding

        def action(session):
            context, person, member, state, binding = eligible(session)
            if (context.version, person.version, member.membership_version) != (
                    expected_collection_version, expected_person_version, expected_membership_version):
                raise WorkflowConflictError('The reviewed collection or appointment changed.')
            if state == 'active':
                return {'status': 'active', 'accountId': binding.account_id}
            if state == 'transfer':
                from nicegui_app.services.login_transfer import complete
                return complete(self.portal, session, binding, principal, command_id)
            if state == 'pending':
                binding.subject = principal.subject
                binding.provider_subject = principal.identity_subject or principal.subject
                binding.verified_at = self.workflow._now()
                binding.version += 1
                return {'status': 'active', 'accountId': binding.account_id}
            account_id = str(uuid4())
            session.add(MemberAccountRecord(id=account_id, prefect_id=person.id, subject=principal.subject,
                status='active', authority='member', version=1, verified_at=self.workflow._now(), command_id=command_id))
            session.flush()
            session.add(LoginIdentityRecord(account_id=account_id, email=binding.email, mailbox_subject=binding.subject,
                issuer=principal.identity_issuer or 'synthetic', provider_subject=principal.identity_subject or principal.subject,
                subject=principal.subject, verified_at=self.workflow._now(), command_id=command_id))
            return {'status': 'active', 'accountId': account_id}

        return self.portal._command('availability_collection_activated', command_id, payload, action,
            activation=True, authorize_before_claim=eligible)

    def submit(self, intent: SubmitIntent):
        from nicegui_app.services.command_outcome import CommandOutcome
        from nicegui_app.persistence.availability_collections import DAYS
        outcome = CommandOutcome()
        try:
            if type(intent) is not SubmitIntent:
                raise ValueError('Capture a complete response intent.')
            principal = self.portal._guard()

            def authorize(session):
                bound = self._authorize(session, intent.collection_id)
                from nicegui_app.persistence.data_lifecycle_models import QuestionnaireContentTombstoneRecord
                if session.scalar(select(QuestionnaireContentTombstoneRecord.collection_id).where(
                        QuestionnaireContentTombstoneRecord.collection_id==intent.collection_id).limit(1)):
                    raise WorkflowConflictError('Disposed collection content cannot be resubmitted or replayed; use receipt lookup.')
                if bound.actor.person.id != intent.identity.person_id or bound.membership.membership_id != intent.identity.membership_id:
                    raise PermissionError('The captured response belongs to a different appointment.')
                return bound

            def action(session):
                bound = authorize(session)
                if (not bound.collection.is_open or bound.collection.version != intent.expected_collection_version
                        or bound.identity() != intent.identity):
                    raise WorkflowConflictError('The collection or verified identity changed; reload before a new submission.')
                pointer = session.get(ResponseCurrent, (intent.collection_id, bound.actor.person.id))
                previous = pointer.revision if pointer else 0
                if previous != intent.expected_response_revision:
                    raise WorkflowConflictError('A newer response exists; review it before correcting.')
                now = self.workflow._now()
                row = ResponseRevision(collection_id=intent.collection_id, person_id=bound.actor.person.id,
                    revision=previous + 1, collection_version=bound.collection.version,
                    membership_id=bound.membership.membership_id, actor_account_id=bound.actor.account.id,
                    identity_id=bound.actor.identity.id, actor_subject=principal.subject,
                    person_version=intent.identity.person_version, membership_version=intent.identity.membership_version,
                    name_snapshot=intent.identity.display_name, class_snapshot=intent.identity.class_name,
                    answer_kind=intent.response.answer_kind, weekday_mask=sum(1 << DAYS.index(day) for day in intent.response.weekdays),
                    explanation=intent.response.explanation, first_ever=intent.response.first_ever, origin='website',
                    application_required=True,
                    definition_version=intent.definition_version, intent_evidence=canonical(intent.payload()),
                    command_id=intent.command_id, created_at=now)
                session.add(row)
                session.flush()
                if pointer is None:
                    session.add(ResponseCurrent(collection_id=row.collection_id, person_id=row.person_id, revision=row.revision))
                else:
                    pointer.revision = row.revision
                session.flush()
                from nicegui_app.services.questionnaire_availability import apply_response
                application = apply_response(session, self.workflow, row, command_id=intent.command_id, now=now,
                    actor_subject=principal.subject, actor_account_id=bound.actor.account.id,
                    intent_evidence=canonical(intent.payload()))
                return {'collectionId': row.collection_id, 'personId': row.person_id, 'membershipId': row.membership_id,
                    'responseRevision': row.revision, 'definitionVersion': row.definition_version,
                    'receivedAt': now.isoformat(), 'needsClarification': row.answer_kind == 'none_available',
                    'application': application, 'committed': True}

            return self.portal._command('availability_response_submitted', intent.command_id, intent.payload(), action,
                account_only=True, authorize_before_claim=authorize, _outcome=outcome)
        except Exception as error:
            error._command_outcome = outcome
            raise

    def _verify_command_backup(self, backup_path: Path, expected: BackupCommandEvidence) -> BackupCheck:
        """Observe exact command/revision bytes without fulfilling an obligation."""
        manifest = backup_path.with_suffix('.manifest.json')

        def hashes():
            if any(p.exists() for p in self.workflow._sqlite_sidecar_paths(backup_path)):
                raise ValueError('Snapshot sidecar')
            return tuple(hashlib.sha256(p.read_bytes()).hexdigest() for p in (backup_path, manifest))

        try:
            before = hashes()
            result = self.workflow.verify_backup(backup_path)
            if not result.get('valid') or result.get('sha256') != before[0]:
                return BackupCheck('pending', 'snapshot_not_verified')
            with sqlite3.connect(f'{backup_path.resolve().as_uri()}?mode=ro&immutable=1', uri=True) as connection:
                connection.row_factory = sqlite3.Row
                command = connection.execute('SELECT operation_type,request_fingerprint,result_json,status FROM operation_commands WHERE command_id=?',
                    (expected.command_id,)).fetchone()
                revision = connection.execute('SELECT * FROM availability_response_revisions WHERE command_id=?', (expected.command_id,)).fetchone()
                application = connection.execute('SELECT * FROM availability_applications WHERE command_id=?', (expected.command_id,)).fetchone()
                changes = [dict(item) for item in connection.execute(
                    'SELECT * FROM availability_changes WHERE command_id=? ORDER BY sequence', (expected.command_id,))]
                matches = (command is not None and tuple(command) == (expected.operation_type, expected.fingerprint, expected.canonical_result, 'committed')
                    and revision is not None and canonical(dict(revision)) == expected.canonical_revision
                    and (canonical(dict(application)) if application is not None else None) == expected.canonical_application
                    and canonical(changes) == expected.canonical_changes)
            if hashes() != before:
                return BackupCheck('pending', 'snapshot_changed')
            return BackupCheck('verified', 'exact_command_observed') if matches else BackupCheck('pending', 'command_not_in_snapshot')
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return BackupCheck('pending', 'snapshot_unavailable')

    def lookup(self, identifier, command_id, *, captured_intent: SubmitIntent):
        from roster_core.command_identity import operation_fingerprint
        if (type(captured_intent) is not SubmitIntent or identifier != captured_intent.collection_id
                or command_id != captured_intent.command_id):
            raise WorkflowConflictError('Use the original captured command and intent.')
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            bound = self._authorize(session, identifier)
            if (bound.actor.person.id != captured_intent.identity.person_id
                    or bound.membership.membership_id != captured_intent.identity.membership_id):
                raise PermissionError('This response is not owned by the current appointment.')
            command = session.get(OperationCommandRecord, command_id)
            if command is None:
                return {'outcome': 'unknown'}
            fingerprint = operation_fingerprint('availability_response_submitted', {**captured_intent.payload(), 'actor': principal.subject})
            if command.operation_type != 'availability_response_submitted' or command.request_fingerprint != fingerprint:
                raise WorkflowConflictError('The retained command has different intent.')
            if command.status != 'committed':
                return {'outcome': 'unknown'}
            receipt = self.workflow._decode_operation_receipt(command.result_json)
            row = session.execute(text('SELECT * FROM availability_response_revisions WHERE command_id=:command'),
                {'command': command_id}).mappings().one_or_none()
            if (row is None or receipt.get('committed') is not True or receipt.get('collectionId') != identifier
                    or receipt.get('personId') != bound.actor.person.id or receipt.get('membershipId') != bound.membership.membership_id
                    or receipt.get('actorEvidence', {}).get('accountId') != bound.actor.account.id
                    or receipt.get('actorEvidence', {}).get('identityId') != bound.actor.identity.id
                    or receipt.get('actorEvidence', {}).get('personId') != bound.actor.person.id
                    or row['actor_account_id'] != bound.actor.account.id or row['identity_id'] != bound.actor.identity.id
                    or row['revision'] != receipt.get('responseRevision')
                    or (row.get('content_state','retained')!='erased' and row['intent_evidence'] != canonical(captured_intent.payload()))
                    or row['collection_id'] != identifier or row['person_id'] != bound.actor.person.id):
                raise WorkflowConflictError('The durable receipt and response do not reconcile.')
            if row.get('content_state','retained')=='erased':
                from nicegui_app.persistence.data_lifecycle import response_proof
                from nicegui_app.data_lifecycle_contract import raw_digest
                proof = response_proof(session.connection().connection.driver_connection,dict(row))
                if proof['originalIntentDigest']!=raw_digest(canonical(captured_intent.payload())):
                    raise WorkflowConflictError('The captured original intent differs from disposed-content proof.')
                from roster_core.command_backup_policy import receipt_fields
                version = self.workflow._command_backup_version(session,command_id)
                return {'outcome':'committed','contentDisposition':'LOGICALLY_ERASED','allCopiesPurged':False,
                    'receipt':{**receipt,'commandId':command_id,
                        **receipt_fields(version,'not_required' if version==2 else 'pending')}}
            identity, response = captured_intent.identity, captured_intent.response
            if type(row['application_required']) is not int or row['application_required'] not in (0, 1):
                raise WorkflowConflictError('The response application evidence is invalid.')
            application_row = session.execute(text('SELECT * FROM availability_applications WHERE command_id=:command'),
                {'command': command_id}).mappings().one_or_none()
            changes = session.execute(text('SELECT * FROM availability_changes WHERE command_id=:command ORDER BY sequence'),
                {'command': command_id}).mappings().all()
            expected_fields = {
                'collection_version': captured_intent.expected_collection_version,
                'revision': captured_intent.expected_response_revision + 1,
                'person_version': identity.person_version, 'membership_version': identity.membership_version,
                'membership_id': identity.membership_id, 'name_snapshot': identity.display_name,
                'class_snapshot': identity.class_name, 'definition_version': captured_intent.definition_version,
                'answer_kind': response.answer_kind, 'weekday_mask': sum(1 << ('MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY').index(day) for day in response.weekdays),
                'explanation': response.explanation, 'first_ever': int(response.first_ever),
                'origin': 'website', 'actor_subject': principal.subject,
            }
            try:
                same_time = datetime.fromisoformat(receipt['receivedAt']).replace(tzinfo=None) == datetime.fromisoformat(row['created_at']).replace(tzinfo=None)
                expected_receipt = {'collectionId': identifier, 'personId': identity.person_id, 'membershipId': identity.membership_id,
                    'responseRevision': row['revision'], 'definitionVersion': captured_intent.definition_version,
                    'receivedAt': receipt['receivedAt'], 'needsClarification': response.answer_kind == 'none_available',
                    'committed': True, 'actorEvidence': receipt['actorEvidence']}
                if row['application_required']:
                    from nicegui_app.services.questionnaire_availability import application_output
                    app = session.get(AvailabilityApplicationRecord, command_id)
                    if app is None or (app.collection_id, app.person_id, app.response_revision, app.membership_id) != (
                            identifier, identity.person_id, row['revision'], identity.membership_id):
                        raise ValueError('Missing application evidence')
                    expected_receipt['application'] = application_output(app)
                elif application_row is not None or changes:
                    raise ValueError('Historical response acquired new application effects')
                coherent = same_time and canonical(receipt) == canonical(expected_receipt) and all(row[key] == value for key, value in expected_fields.items())
            except (KeyError, ValueError, TypeError):
                coherent = False
            if not coherent:
                raise WorkflowConflictError('The durable receipt and response do not reconcile.')
            evidence = BackupCommandEvidence(command_id, command.operation_type, command.request_fingerprint,
                command.result_json, canonical(dict(row)), canonical(dict(application_row)) if application_row else None,
                canonical([dict(change) for change in changes]))
            backup_version = self.workflow._command_backup_version(session, command_id)
            obligation = session.scalar(select(BackupObligationRecord).where(BackupObligationRecord.command_id == command_id))
            path = Path(obligation.backup_path) if obligation and obligation.status == 'completed' and obligation.backup_path else None
            binding = (bound.actor.account.id, bound.actor.identity.id, bound.actor.identity.version, bound.membership.membership_id)
        check = (BackupCheck('not_required', 'policy_not_required') if backup_version == 2 else
            self._verify_command_backup(path, evidence) if path else BackupCheck('pending', 'obligation_pending'))
        # File verification can take time. Re-enter the ordinary authority boundary before delivery.
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            bound = self._authorize(session, identifier)
            if binding != (bound.actor.account.id, bound.actor.identity.id, bound.actor.identity.version, bound.membership.membership_id):
                raise PermissionError('The response owner changed during verification.')
        from roster_core.command_backup_policy import receipt_fields
        return {'outcome': 'committed', 'receipt': {**receipt, 'commandId': command_id,
            **receipt_fields(backup_version, check.status)}}

    @staticmethod
    def _page_input(page, query=''):
        if type(page) is not int or not 1 <= page <= 2**31 - 1 or type(query) is not str or len(query) > 100:
            raise ValueError('Choose a valid page and a search of at most 100 characters.')

    def head_collections(self, *, page=1):
        self._page_input(page)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, year = self.portal._study_head(session)
            scope = (CollectionCurrent.team_id == 'study_prefects', CollectionCurrent.year_start == year)
            total = session.scalar(select(func.count()).select_from(CollectionCurrent).where(*scope))
            pages = max(1, (total + 19) // 20)
            page = min(page, pages)
            rows = session.scalars(select(CollectionCurrent).where(*scope).order_by(CollectionCurrent.year_start.desc(), CollectionCurrent.collection_id)
                .offset((page - 1) * 20).limit(20))
            return {'yearStart': year, 'page': page, 'pages': pages, 'total': total, 'items': [self._context(session, r.collection_id).to_transport() for r in rows]}

    def expected(self, identifier, *, page=1, query='', followup_only=False):
        self._page_input(page, query)
        if type(followup_only) is not bool:
            raise ValueError('Choose an explicit follow-up filter.')
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, context = self._head_context(session, identifier)
            m = TeamMembershipRecord
            eligible = _on_collection_list(context, member_business_time(session).membership_date)
            projection = select(PersonRecord.id.label('person_id'), PersonRecord.name_zh.label('name'),
                m.membership_id, m.class_name, m.role_code, eligible.label('expected'),
                MemberEmailRecord.subject.label('mapped'),
                MemberAccountRecord.id.label('account_id'), MemberAccountRecord.status.label('account_status'),
                ResponseCurrent.revision, ResponseRevision.created_at, ResponseRevision.answer_kind, ResponseRevision.content_state).select_from(m)
            projection = projection.join(PersonRecord, PersonRecord.id == m.person_id)
            projection = projection.outerjoin(PersonMergeRecord, PersonMergeRecord.source_id == PersonRecord.id)
            projection = projection.outerjoin(MemberEmailRecord, MemberEmailRecord.prefect_id == PersonRecord.id)
            projection = projection.outerjoin(MemberAccountRecord, MemberAccountRecord.prefect_id == PersonRecord.id)
            projection = projection.outerjoin(ResponseCurrent, and_(ResponseCurrent.collection_id == identifier, ResponseCurrent.person_id == PersonRecord.id))
            projection = projection.outerjoin(ResponseRevision, and_(ResponseRevision.collection_id == ResponseCurrent.collection_id,
                ResponseRevision.person_id == ResponseCurrent.person_id, ResponseRevision.revision == ResponseCurrent.revision))
            projection = projection.where(m.team_id == 'study_prefects', m.year_start == context.year_start,
                or_(eligible, ResponseCurrent.revision.is_not(None)))
            applied = select(AvailabilityApplicationRecord.command_id).where(
                AvailabilityApplicationRecord.collection_id == identifier,
                AvailabilityApplicationRecord.person_id == PersonRecord.id,
                AvailabilityApplicationRecord.response_revision == ResponseCurrent.revision,
                AvailabilityApplicationRecord.membership_id == m.membership_id,
                AvailabilityApplicationRecord.status == 'applied').correlate(PersonRecord, ResponseCurrent, m).exists()
            application_state = case((ResponseCurrent.revision.is_(None), 'awaiting_response'),
                (ResponseRevision.content_state=='erased','content_disposed'),
                (~eligible, 'historical'),
                (~applied, 'application_pending'), (ResponseRevision.answer_kind == 'none_available', 'none_available'),
                else_='applied')
            projection = projection.add_columns(application_state.label('availability_status'))
            all_rows = projection.subquery()
            summary = session.execute(select(
                func.coalesce(func.sum(case((all_rows.c.expected, 1), else_=0)), 0),
                func.coalesce(func.sum(case((and_(all_rows.c.expected, all_rows.c.revision.is_not(None)), 1), else_=0)), 0),
                func.coalesce(func.sum(case((and_(all_rows.c.expected, all_rows.c.answer_kind == 'none_available'), 1), else_=0)), 0),
                func.coalesce(func.sum(case((and_(~all_rows.c.expected, all_rows.c.revision.is_not(None)), 1), else_=0)), 0),
                func.coalesce(func.sum(case((and_(all_rows.c.expected, all_rows.c.availability_status != 'applied'), 1), else_=0)), 0),
                func.coalesce(func.sum(case((and_(all_rows.c.expected, all_rows.c.availability_status == 'application_pending'), 1), else_=0)), 0))).one()
            if query:
                projection = projection.where(or_(PersonRecord.name_zh.contains(query, autoescape=True),
                    PersonRecord.name_en.contains(query, autoescape=True), m.class_name.contains(query, autoescape=True)))
            if followup_only:
                projection = projection.where(eligible, application_state != 'applied')
            total = session.scalar(select(func.count()).select_from(projection.subquery()))
            pages = max(1, (total + 19) // 20)
            page = min(page, pages)
            items = []
            from nicegui_app.services.member_registration import listed_mailboxes
            registered = listed_mailboxes(session, context.year_start)
            from nicegui_app.services.member_profile_settings import classifications_in_session
            login = LoginIdentityRecord
            bound = select(login.id).where(login.account_id == MemberAccountRecord.id,
                login.bound.is_(True), login.enabled.is_(True))
            page_rows = session.execute(projection.add_columns(
                bound.where(login.verified_at.is_not(None)).exists().label('verified'),
                bound.where(login.verified_at.is_(None), login.subject.is_(None)).exists().label('prepared'))
                .order_by(PersonRecord.name_zh, PersonRecord.id).offset((page - 1) * 20).limit(20)).all()
            people = {row.membership_id: row.person_id for row in page_rows}
            classifications = classifications_in_session(session, 'study_prefects', context.year_start, people)
            pending = {}
            if people:
                reduction = AvailabilityReductionRecord
                for request in session.execute(select(reduction.id, reduction.version, reduction.prefect_id,
                        func.json_extract(reduction.intent, '$.membershipId').label('membership_id'))
                        .where(reduction.prefect_id.in_(tuple(people.values())), reduction.status == 'pending')
                        .order_by(reduction.created_at.desc(), reduction.id)):
                    if people.get(request.membership_id) == request.prefect_id:
                        pending.setdefault(request.membership_id, {'id': request.id, 'version': request.version})
            for row in page_rows:
                items.append({'personId': row.person_id, 'membershipId': row.membership_id, 'displayName': row.name,
                    'className': row.class_name, 'expected': bool(row.expected),
                    'binding': 'mapped' if row.mapped or row.account_id else 'unmapped',
                    'access': 'active' if row.account_status == 'active' and row.verified else
                        'not_activated' if row.account_id is None or row.account_status == 'active' and row.prepared else 'unavailable',
                    'revision': row.revision, 'receivedAt': row.created_at.isoformat() if row.created_at else None,
                    'needsClarification': bool(row.expected) and row.content_state!='erased' and row.answer_kind == 'none_available',
                    **({'contentDisposition':'LOGICALLY_ERASED'} if row.content_state=='erased' else {}),
                    'availabilityStatus': row.availability_status,
                    'pendingReduction': pending.get(row.membership_id) if row.expected else None,
                    'classification': classifications[row.membership_id]})
                if (registered and row.account_id is None and row.role_code == 'study_prefect'
                        and registered.get(row.mapped) != row.person_id):
                    items[-1]['access'] = 'not_listed'
            return {'collection': context.to_transport(), 'page': page, 'pages': pages, 'total': total, 'items': items,
                'expectedCount': summary[0], 'receivedCount': summary[1], 'clarificationCount': summary[2], 'historicalCount': summary[3],
                'followupCount': summary[4], 'applicationPendingCount': summary[5]}

    def head_response(self, identifier, person_id):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, context = self._head_context(session, identifier)
            response = self._response(session, identifier, person_id)
            if response is None:
                selected_membership(session, context, person_id)
                return None
            m = TeamMembershipRecord
            if not session.scalar(select(_on_collection_list(context, member_business_time(session).membership_date))
                    .select_from(m).outerjoin(PersonMergeRecord, PersonMergeRecord.source_id == m.person_id)
                    .where(m.membership_id == response['membershipId'])):
                response['historical'] = True
                response['needsClarification'] = False
            return response

    def head_application_preview(self, identifier, person_id):
        from nicegui_app.services.questionnaire_availability import resolution_preview
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, context = self._head_context(session, identifier)
            selected_membership(session, context, person_id)
            return resolution_preview(session, self.workflow, identifier, person_id)

    def resolve_application(self, identifier, person_id, *, expected_response_revision,
                            expected_membership_version, preview_fingerprint, command_id):
        """Explicit Head recheck after impacts are resolved; never edits an answer."""
        from nicegui_app.services.questionnaire_availability import resolve_pending
        collection_id(identifier)
        positive_version(expected_response_revision)
        positive_version(expected_membership_version)
        if (type(preview_fingerprint) is not str or len(preview_fingerprint) != 64
                or any(char not in '0123456789abcdef' for char in preview_fingerprint)):
            raise ValueError('Use the complete application preview.')
        command_id = normalize_command_id(command_id)
        principal = self.portal._guard()
        payload = {'collectionId': identifier, 'personId': person_id,
            'expectedResponseRevision': expected_response_revision,
            'expectedMembershipVersion': expected_membership_version, 'previewFingerprint': preview_fingerprint}

        def authorize(session):
            actor, context = self._head_context(session, identifier)
            selected_membership(session, context, person_id)
            return actor

        def action(session):
            actor = authorize(session)
            application = resolve_pending(session, self.workflow, identifier, person_id,
                expected_response_revision=expected_response_revision,
                expected_membership_version=expected_membership_version, preview_fingerprint=preview_fingerprint,
                command_id=command_id, now=self.workflow._now(), actor_subject=principal.subject,
                actor_account_id=actor.account.id, intent_evidence=canonical(payload))
            return {'collectionId': identifier, 'personId': person_id,
                'responseRevision': expected_response_revision, 'application': application, 'committed': True}

        from nicegui_app.services.command_outcome import CommandOutcome
        outcome = CommandOutcome()
        try:
            return self.portal._command('availability_response_application_resolved', command_id, payload, action,
                study_head=True, authorize_before_claim=authorize, _outcome=outcome)
        except Exception as error:
            error._command_outcome = outcome
            raise
