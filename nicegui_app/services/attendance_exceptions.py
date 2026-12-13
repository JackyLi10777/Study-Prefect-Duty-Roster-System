"""Grant-bound, policy-explicit record-only exceptions on current publications."""
import os
from sqlalchemy import select, text as sql_text
from roster_policy.configurable import row_for_seat
from nicegui_app.attendance_contract import (CAPABILITY, WRITE_OPERATIONS, SCHEMA, POLICY_OPERATION,
    GRANT_OPERATION, REVIEW_OPERATION, canonical, decode, digest, exception_id, integer,
    policy_document, runtime_policy, text)
from nicegui_app.persistence.models import (GlobalGrantRecord, MemberAccountRecord,
    TeacherReaderRecord, OperationCommandRecord, PersonRecord)
from nicegui_app.persistence.attendance_models import (AttendancePolicyRevisionRecord as Policy,
    AttendancePolicyCurrentRecord as PolicyCurrent, AttendanceExceptionRevisionRecord as Revision,
    AttendanceExceptionCurrentRecord as Current)
from nicegui_app.services.member_authorization import resolve_actor
from nicegui_app.services.member_security import record_event
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.dated_document import service_display_fields


def current_policy(session, principal, *, expected_revision=None, check_runtime=True):
    validate_storage(session)
    pointer = session.get(PolicyCurrent, 1)
    if pointer is None:
        raise PermissionError('Attendance policy is not configured.')
    row = session.get(Policy, pointer.revision)
    command = session.get(OperationCommandRecord, row.command_id) if row else None
    result = decode(command.result_json) if command and command.status == 'committed' else {}
    value = policy_document(decode(row.document)) if row else None
    if (row is None or command is None or canonical(value) != row.document or command.operation_type != POLICY_OPERATION
            or result.get('policyRevision') != pointer.revision or result.get('policyDigest') != digest(value)):
        raise WorkflowConflictError('Attendance policy evidence needs recovery review.')
    if expected_revision is not None and integer(expected_revision, minimum=1) != pointer.revision:
        raise WorkflowConflictError('Attendance policy changed; review it again.')
    return pointer.revision, runtime_policy(value, os.environ, principal) if check_runtime else value


def authorize_reader(session, principal, *, expected_policy=None):
    """Also called by the sole command owner before claim, including every replay."""
    from nicegui_app.services.teacher_readers import TeacherReaders
    # Use its history-aware identity/reader check; no upgrade to the reader grant.
    actor, reader = TeacherReaders._reader(None, session, principal)
    grant = session.get(GlobalGrantRecord, (actor.account.id, CAPABILITY))
    if grant is None or not grant.active or type(grant.version) is not int or grant.version < 1:
        raise PermissionError('A separate current attendance-exception capability is required.')
    _validate_grant(session, grant)
    revision, policy = current_policy(session, principal, expected_revision=expected_policy)
    return actor, reader, grant, revision, policy


def validate_storage(session):
    from nicegui_app.persistence.attendance_proofs import validate_attendance_storage
    def execute(statement, parameters=()):
        # Translate the validator's fixed qmark SQL into bound SQLAlchemy args;
        # SQL and data stay separate. No interpolated caller input is accepted.
        parts = statement.split('?')
        if len(parts) != len(parameters) + 1:
            raise ValueError('Attendance validator parameter allocation differs.')
        converted = ''.join(part + (':p' + str(index) if index < len(parameters) else '')
            for index, part in enumerate(parts))
        return session.execute(sql_text(converted), {'p' + str(index): value for index, value in enumerate(parameters)})
    try:
        validate_attendance_storage(execute)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        raise WorkflowConflictError('Attendance evidence needs recovery review.') from error


def _validate_grant(session, grant):
    validate_storage(session)
    from nicegui_app.persistence.models import IdentitySecurityEventRecord
    event = session.scalar(select(IdentitySecurityEventRecord).where(
        IdentitySecurityEventRecord.command_id == grant.command_id))
    command = session.get(OperationCommandRecord, grant.command_id)
    receipt = decode(command.result_json) if command and command.status == 'committed' else {}
    evidence = decode(event.evidence) if event else {}
    expected = {'accountId': grant.account_id, 'capability': CAPABILITY,
        'active': grant.active, 'version': grant.version}
    if (event is None or command is None or event.kind != GRANT_OPERATION or event.target_account_id != grant.account_id
            or command.operation_type != GRANT_OPERATION or receipt.get('attendanceGrant') != expected
            or evidence.get('after') != expected):
        raise WorkflowConflictError('Attendance capability evidence needs recovery review.')


def current_publications(workflow, session):
    from nicegui_app.services.member_home import _metadata
    metadata = _metadata(session)
    values = workflow._current_publications(session)
    if {(value.identity.value, value.version, value.status) for value in values} != {
            (key, version, status) for key, version, _, _, status, _ in metadata}:
        raise WorkflowConflictError('Current publications need recovery review.')
    return values


def published_cell(workflow, session, identity, publication_version, cell):
    integer(publication_version, minimum=1)
    identity, cell = text(identity, limit=200), text(cell, limit=200)
    values = current_publications(workflow, session)
    value = next((value for value in values if value.identity.value == identity
        and value.status == 'published'), None)
    if value is None or value.version != publication_version:
        raise WorkflowConflictError('Review the exact current published roster version.')
    selected = next((item for item in value.plan.cells if item.key.value == cell), None)
    if selected is None or selected.state != 'assigned' or not selected.prefect_id:
        raise ValueError('Select one assigned cell in the current published roster.')
    return {'publicationId': identity, 'publicationVersion': publication_version,
        'cell': cell, 'personId': selected.prefect_id}


def history(session, identity):
    validate_storage(session)
    pointer = session.get(Current, identity)
    rows = session.scalars(select(Revision).where(Revision.exception_id == identity)
        .order_by(Revision.version)).all()
    if not rows:
        if pointer is not None:
            raise WorkflowConflictError('Attendance pointer has no history.')
        return []
    if pointer is None or pointer.version != len(rows):
        raise WorkflowConflictError('Attendance history or current pointer is incomplete.')
    result, previous = [], None
    for version, row in enumerate(rows, 1):
        document = decode(row.document)
        command = session.get(OperationCommandRecord, row.command_id)
        receipt = decode(command.result_json) if command and command.status == 'committed' else {}
        if (row.version != version or document.get('schema') != SCHEMA
                or document.get('exceptionId') != identity or document.get('version') != version
                or document.get('previousDigest') != (digest(previous) if previous else None)
                or exception_id(row.publication_id, row.publication_version, row.cell) != identity
                or document.get('target') != {'publicationId': row.publication_id,
                    'publicationVersion': row.publication_version, 'cell': row.cell,
                    'personId': document.get('target', {}).get('personId')}
                or document.get('policyRevision') != row.policy_revision
                or canonical(document) != row.document
                or command is None or command.operation_type not in WRITE_OPERATIONS | {REVIEW_OPERATION}
                or receipt.get('exceptionId') != identity or receipt.get('version') != version
                or receipt.get('revisionDigest') != digest(document)):
            raise WorkflowConflictError('Immutable attendance history needs recovery review.')
        result.append(document)
        previous = document
    return result


def display_history(session, rows, policies):
    """Show the label in force when each record was made. Leave audit documents intact."""
    result = []
    for row in rows:
        revision = row['policyRevision']
        if revision not in policies:
            saved = session.get(Policy, revision)
            if saved is None:
                raise WorkflowConflictError('Attendance policy history unavailable.')
            policies[revision] = policy_document(decode(saved.document))
        policy = policies[revision]
        if digest(policy) != row['policyDigest']:
            raise WorkflowConflictError('Attendance policy revision does not match the record.')
        result.append({**row, 'stateLabel': policy['states'][row['state']]})
    return result


def may_correct(rows, policy, account_id):
    return (not rows or policy['correctionAuthority'] != 'recording_teacher'
            or rows[0]['recordedBy'] == account_id)


def read_version(session, authority, revision, policy, publications):
    pointers = list(session.execute(select(Current.exception_id, Current.version)
        .order_by(Current.exception_id)).tuples())
    return digest({'authority': authority, 'policyRevision': revision, 'policyDigest': digest(policy),
        'publications': [(value.identity.value, value.version, value.status) for value in publications],
        'pointers': [list(row) for row in pointers]})


class AttendanceExceptions:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def can_record(self):
        """Use the same live access check as the record form, without loading duties."""
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            try:
                authorize_reader(session, principal)
            except PermissionError:
                return False
            return True

    def revision(self, *, reviewer=False):
        if type(reviewer) is not bool:
            raise ValueError('Choose an exact attendance view.')
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            if reviewer:
                actor = resolve_actor(session, principal, system_admin=True, require_team=False)
                policy_revision, policy = current_policy(session, principal)
                authority = actor.evidence()
            else:
                actor, reader, grant, policy_revision, policy = authorize_reader(session, principal)
                authority = {'actor': actor.evidence(), 'readerId': reader.id,
                    'readerVersion': reader.version, 'grantVersion': grant.version}
            publications = current_publications(self.workflow, session)
            return {'readVersion': read_version(session, authority, policy_revision, policy, publications)}

    def choices(self, *, reviewer=False, page=1):
        if type(reviewer) is not bool:
            raise ValueError('Choose an exact attendance view.')
        integer(page, minimum=1)
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            if reviewer:
                actor = resolve_actor(session, principal, system_admin=True, require_team=False)
                revision, policy = current_policy(session, principal)
                authority = actor.evidence()
            else:
                actor, reader, grant, revision, policy = authorize_reader(session, principal)
                authority = {'actor': actor.evidence(), 'readerId': reader.id,
                    'readerVersion': reader.version, 'grantVersion': grant.version}
            result, total = [], 0
            policies = {revision: policy}
            publications = current_publications(self.workflow, session)
            for publication in publications:
                if publication.status != 'published':
                    continue
                for cell in publication.plan.cells:
                    if cell.state != 'assigned' or not cell.prefect_id:
                        continue
                    total += 1
                    if not (page - 1) * 20 <= total - 1 < page * 20:
                        continue
                    target = {'publicationId': publication.identity.value, 'publicationVersion': publication.version,
                        'cell': cell.key.value, 'personId': cell.prefect_id}
                    identity = exception_id(publication.identity.value, publication.version, cell.key.value)
                    person = next(person for person in publication.plan.people if person.id == cell.prefect_id)
                    audits = [{'identity': key, 'publicationVersion': version} for key, version in session.execute(
                        select(Revision.exception_id, Revision.publication_version).where(
                            Revision.publication_id == publication.identity.value, Revision.cell == cell.key.value)
                        .distinct().order_by(Revision.publication_version)).tuples()]
                    duty = row_for_seat(publication.plan.schedule, cell.key)
                    records = history(session, identity)
                    result.append({'target': target, 'exceptionId': identity,
                        'history': display_history(session, records, policies),
                        'canCorrect': not reviewer and may_correct(records, policy, actor.account.id),
                        'room': duty.room, 'serviceStart': duty.service.start, 'serviceEnd': duty.service.end,
                        'name': person.name, 'date': cell.key.duty_date.isoformat(), 'auditHistories': audits,
                        'post': cell.key.business.value, 'seatIndex': cell.key.seat_index,
                        **service_display_fields(publication.plan, cell.key)})
            return {'policyRevision': revision, 'policy': policy, 'items': result, 'page': page,
                'pages': max(1, (total + 19) // 20), 'total': total,
                'readVersion': read_version(session, authority, revision, policy, publications)}

    def grant_directory(self):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            resolve_actor(session, principal, system_admin=True, require_team=False)
            revision, policy = current_policy(session, principal, check_runtime=False)
            rows = []
            for reader in session.scalars(select(TeacherReaderRecord).where(TeacherReaderRecord.account_id.is_not(None))):
                grant = session.get(GlobalGrantRecord, (reader.account_id, CAPABILITY))
                if grant:
                    _validate_grant(session, grant)
                rows.append({'readerId': reader.id, 'accountId': reader.account_id, 'activeReader': reader.active,
                    'attendanceActive': bool(grant and grant.active), 'grantVersion': grant.version if grant else 0,
                    'name': session.get(PersonRecord, reader.person_id).name_zh, 'email': reader.email})
            return {'policyRevision': revision, 'policy': policy, 'items': rows}

    def policy(self):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            resolve_actor(session, principal, system_admin=True, require_team=False)
            validate_storage(session)
            pointer = session.get(PolicyCurrent, 1)
            if pointer is None:
                return {'policyRevision': 0, 'policy': None}
            revision, value = current_policy(session, principal, check_runtime=False)
            return {'policyRevision': revision, 'policy': value}

    def save_policy(self, document, *, expected_revision, confirmed, command_id):
        integer(expected_revision)
        if confirmed is not True:
            raise ValueError('Explicitly confirm the attendance policy.')
        principal = self.portal._guard()
        document = runtime_policy(document, os.environ, principal)
        def authorize(session):
            validate_storage(session)
            runtime_policy(document, os.environ, principal)
        def perform(session):
            actor = resolve_actor(session, principal, system_admin=True, require_team=False)
            pointer = session.get(PolicyCurrent, 1)
            if (pointer.revision if pointer else 0) != expected_revision:
                raise WorkflowConflictError('Attendance policy changed.')
            if pointer:
                current_policy(session, principal, check_runtime=False)
            elif session.scalar(select(Policy.revision).limit(1)) is not None:
                raise WorkflowConflictError('Attendance policy pointer is missing.')
            revision = expected_revision + 1
            session.add(Policy(revision=revision, document=canonical(document), command_id=command_id,
                actor_id=actor.account.id, created_at=self.workflow._now()))
            session.flush()
            if pointer:
                pointer.revision = revision
            else:
                session.add(PolicyCurrent(id=1, revision=revision))
            return {'policyRevision': revision, 'policyDigest': digest(document), 'effect': 'RECORD_ONLY'}
        return self.portal._observed_command(POLICY_OPERATION, command_id,
            {'document': document, 'expectedRevision': expected_revision, 'confirmed': True}, perform,
            system_admin=True, authorize_before_claim=authorize)

    def change_grant(self, account_id, *, active, expected_version, policy_revision, reason, confirmed, command_id):
        integer(expected_version)
        if type(active) is not bool or confirmed is not True:
            raise ValueError('Explicitly confirm granting or revoking the separate capability.')
        account_id, reason = text(account_id, limit=64), text(reason)
        principal = self.portal._guard()
        def authorize(session):
            resolve_actor(session, principal, system_admin=True, require_team=False)
            validate_storage(session)
            # Revocation must remain possible while the feature is disabled.
            if active:
                current_policy(session, principal, expected_revision=policy_revision)
        def perform(session):
            actor = resolve_actor(session, principal, system_admin=True, require_team=False)
            target = session.get(MemberAccountRecord, account_id)
            if target is None:
                raise ValueError('Choose an exact existing account.')
            if active:
                from nicegui_app.services.teacher_readers import validate
                validate(session)
                reader = session.scalar(select(TeacherReaderRecord).where(
                    TeacherReaderRecord.account_id == account_id, TeacherReaderRecord.active.is_(True)))
                if target.status != 'active' or reader is None or reader.person_id != target.prefect_id:
                    raise PermissionError('Grant attendance only to an activated current reader.')
            row = session.get(GlobalGrantRecord, (account_id, CAPABILITY))
            if (row.version if row else 0) != expected_version:
                raise WorkflowConflictError('Attendance capability changed; review it again.')
            if row:
                _validate_grant(session, row)
                row.active, row.version, row.command_id = active, row.version + 1, command_id
            else:
                if not active:
                    raise ValueError('There is no attendance grant to revoke.')
                row = GlobalGrantRecord(account_id=account_id, grant=CAPABILITY, active=True,
                    version=1, command_id=command_id)
                session.add(row)
            after = {'accountId': account_id, 'capability': CAPABILITY, 'active': active, 'version': row.version}
            record_event(session, self.workflow, command_id=command_id, actor=actor, target=target,
                kind=GRANT_OPERATION, evidence={'after': after, 'policyRevision': policy_revision, 'reason': reason})
            return {'attendanceGrant': after}
        return self.portal._observed_command(GRANT_OPERATION, command_id,
            {'accountId': account_id, 'active': active, 'expectedVersion': expected_version,
             'policyRevision': policy_revision, 'reason': reason, 'confirmed': True}, perform,
            system_admin=True, authorize_before_claim=authorize)

    def snapshot(self, publication_id, publication_version, cell):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, reader, grant, revision, policy = authorize_reader(session, principal)
            target = published_cell(self.workflow, session, publication_id, publication_version, cell)
            identity = exception_id(publication_id, publication_version, cell)
            return {'target': target, 'exceptionId': identity, 'history': history(session, identity),
                'policyRevision': revision, 'policy': policy, 'readerId': reader.id, 'grantVersion': grant.version}

    def audit_history(self, identity, *, reviewer=False):
        if type(reviewer) is not bool:
            raise ValueError('Choose an exact attendance history view.')
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            if reviewer:
                resolve_actor(session, principal, system_admin=True, require_team=False)
                current_policy(session, principal)
            else:
                authorize_reader(session, principal)
            rows = history(session, text(identity, limit=64))
            if not rows:
                return []
            # A changed version does not erase history, but withdrawal removes
            # the teacher surface just as it removes ordinary published reads.
            target = rows[0]['target']['publicationId']
            values = current_publications(self.workflow, session)
            if not any(value.identity.value == target and value.status == 'published' for value in values):
                raise PermissionError('This publication is no longer available to attendance readers.')
            return display_history(session, rows, {})

    def record(self, publication_id, publication_version, cell, *, expected_version, policy_revision,
               state, reason, confirmed, command_id):
        integer(expected_version)
        if confirmed is not True:
            raise ValueError('Explicitly confirm the attendance exception.')
        state, reason = text(state, limit=40), text(reason)
        principal = self.portal._guard()
        identity = exception_id(publication_id, publication_version, cell)
        operation = 'attendance_exception_recorded' if expected_version == 0 else 'attendance_exception_corrected'
        def authorize(session):
            authorize_reader(session, principal, expected_policy=policy_revision)
            published_cell(self.workflow, session, publication_id, publication_version, cell)
            history(session, identity)
        def perform(session):
            actor, reader, grant, revision, policy = authorize_reader(session, principal, expected_policy=policy_revision)
            target = published_cell(self.workflow, session, publication_id, publication_version, cell)
            rows = history(session, identity)
            if len(rows) != expected_version:
                raise WorkflowConflictError('Attendance exception changed; review it again.')
            if state not in policy['states']:
                raise ValueError('Choose an exact state in the current attendance policy.')
            if not may_correct(rows, policy, actor.account.id):
                raise PermissionError('Only the recording teacher may correct this exception under this policy.')
            document = {'schema': SCHEMA, 'exceptionId': identity, 'version': expected_version + 1,
                'target': target, 'policyRevision': revision, 'policyDigest': digest(policy),
                'state': state, 'reason': reason, 'status': 'PENDING_REVIEW' if policy['reviewMode'] ==
                    'SYSTEM_ADMINISTRATOR_REQUIRED' else 'RECORDED', 'effect': 'RECORD_ONLY',
                'recordedBy': rows[0]['recordedBy'] if rows else actor.account.id,
                'actorEvidence': actor.evidence(), 'readerId': reader.id, 'readerVersion': reader.version,
                'capabilityVersion': grant.version, 'previousDigest': digest(rows[-1]) if rows else None,
                'action': 'CORRECT' if rows else 'RECORD'}
            return self._append(session, document, command_id)
        return self.portal._observed_command(operation, command_id,
            {'publicationId': publication_id, 'publicationVersion': publication_version, 'cell': cell,
             'expectedVersion': expected_version, 'policyRevision': policy_revision, 'state': state,
             'reason': reason, 'confirmed': True}, perform, reader_capability=CAPABILITY,
            authorize_before_claim=authorize)

    def review(self, publication_id, publication_version, cell, *, expected_version, policy_revision,
               approved, reason, confirmed, command_id):
        integer(expected_version, minimum=1)
        if type(approved) is not bool or confirmed is not True:
            raise ValueError('Explicitly confirm the review disposition.')
        reason = text(reason)
        principal = self.portal._guard()
        identity = exception_id(publication_id, publication_version, cell)
        def authorize(session):
            resolve_actor(session, principal, system_admin=True, require_team=False)
            current_policy(session, principal, expected_revision=policy_revision)
            published_cell(self.workflow, session, publication_id, publication_version, cell)
            history(session, identity)
        def perform(session):
            actor = resolve_actor(session, principal, system_admin=True, require_team=False)
            revision, policy = current_policy(session, principal, expected_revision=policy_revision)
            rows = history(session, identity)
            if len(rows) != expected_version or rows[-1]['status'] != 'PENDING_REVIEW':
                raise WorkflowConflictError('Review the exact pending exception version.')
            if policy['reviewMode'] != 'SYSTEM_ADMINISTRATOR_REQUIRED':
                raise PermissionError('This policy has no review action.')
            previous = rows[-1]
            if previous['state'] not in policy['states']:
                raise WorkflowConflictError('The current policy requires the teacher to review the exception state again.')
            document = {**previous, 'version': expected_version + 1, 'policyRevision': revision,
                'policyDigest': digest(policy), 'status': 'REVIEWED' if approved else 'REJECTED',
                'action': 'REVIEW', 'reviewReason': reason, 'reviewActorEvidence': actor.evidence(),
                'previousDigest': digest(previous)}
            return self._append(session, document, command_id)
        return self.portal._observed_command(REVIEW_OPERATION, command_id,
            {'publicationId': publication_id, 'publicationVersion': publication_version, 'cell': cell,
             'expectedVersion': expected_version, 'policyRevision': policy_revision, 'approved': approved,
             'reason': reason, 'confirmed': True}, perform, system_admin=True, authorize_before_claim=authorize)

    def _append(self, session, document, command_id):
        identity, version, target = document['exceptionId'], document['version'], document['target']
        session.add(Revision(exception_id=identity, version=version, publication_id=target['publicationId'],
            publication_version=target['publicationVersion'], cell=target['cell'], policy_revision=document['policyRevision'],
            document=canonical(document), command_id=command_id, created_at=self.workflow._now()))
        session.flush()
        pointer = session.get(Current, identity)
        if pointer:
            pointer.version = version
        else:
            session.add(Current(exception_id=identity, version=version))
        return {'exceptionId': identity, 'version': version, 'revisionDigest': digest(document),
            'target': target, 'status': document['status'], 'effect': 'RECORD_ONLY'}
