"""School list import, current-year eligibility, receipts and questionnaire hand-off."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy", reason="Requires the installed application runtime")
pytest.importorskip("openpyxl", reason="Requires the spreadsheet runtime")
from sqlalchemy import func, select

from nicegui_app.member_identity import member_subject
from nicegui_app.persistence.models import (
    AvailabilityChangeRecord, LoginIdentityRecord, MemberAccountRecord, MemberEmailRecord, OperationCommandRecord, PersonRecord,
    PrefectAvailabilityRecord, TeamMembershipRecord,
)
from nicegui_app.services.member_registration import StudyRegistration
from nicegui_app.services.workflow_types import PrefectInput, WorkflowConflictError
from nicegui_app.utils.registration_list import StudentRow
from nicegui_app.access_context import AccessMode, PageContext, Principal
from nicegui_app.services.availability_collection_types import IdentitySnapshot, ResponseInput, SubmitIntent
from nicegui_app.services.member_portal import MemberPortal
from nicegui_app.services.operation_context import PageContextWorkflowAdapter
from nicegui_app.services.roster_workflow import RosterWorkflow


def admin(workflow):
    context = PageContext.create(Principal(AccessMode.ADMIN, 'synthetic-operator', session_id='synthetic-session'))
    return PageContextWorkflowAdapter(workflow, context)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('MEMBER_ACCESS_ENABLED', '1')
    monkeypatch.delenv('SING_YIN_INITIAL_HEAD_SUBJECT', raising=False)
    workflow = RosterWorkflow(database_path=tmp_path / 'registration.sqlite3', backup_dir=tmp_path / 'backups')
    workflow.bootstrap()

    def portal(principal):
        return MemberPortal(workflow, PageContext.create(principal), identity_guard=lambda p: p.require_active())

    local = portal(Principal(AccessMode.LOCAL_MAINTENANCE, 'synthetic-setup'))

    def add(name, email, role='study_prefect', *, class_name='4A'):
        profile = PrefectInput(name_zh=name, form='F.4', class_name=class_name, role_code=role,
                               available_days=('MONDAY', 'TUESDAY', 'WEDNESDAY'))
        person = admin(workflow).create_prefect(profile, command_id='add-' + uuid4().hex)
        local.provision_email(person['id'], email, expected_version=person['version'], command_id='mail-' + uuid4().hex)
        return person

    def member(email):
        return portal(Principal(AccessMode.MEMBER, member_subject(email), session_id='synthetic-session',
                                expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))

    try:
        yield workflow, local, add, member
    finally:
        workflow.sessions.kw['bind'].dispose()


@pytest.fixture
def head_collection(setup, monkeypatch):
    workflow, _, add, member = setup
    address = 'list-head@example.test'
    add('合成隊長', address, 'head')
    monkeypatch.setenv('SING_YIN_INITIAL_HEAD_SUBJECT', member_subject(address))
    head = member(address)
    head.activate(command_id='activate-head')
    return workflow, head, head.availability_collections()


def test_account_choices_show_current_classes_and_protect_the_only_head(head_collection, setup):
    _, head, _ = head_collection
    _, _, add, member = setup
    peers = {}
    for group in ("4A", "4B"):
        address = f"peer-{group.lower()}@example.test"
        add("同名隊員", address, class_name=group)
        peers[member(address).activate(command_id="join-" + group)["accountId"]] = group

    access = head.security()
    choices = access.accounts(query="同名", with_page=True)["items"]
    assert {row["id"]: row["className"] for row in choices} == peers
    assert all("email" not in row and "logins" not in row for row in choices)
    assert all(not access.account(peer)["requiresHandover"] for peer in peers)

    own = access.account(access.page()["accountId"])
    assert own["requiresHandover"] and not own["logins"][0]["canDisable"]
    with pytest.raises(WorkflowConflictError, match="last usable Head"):
        access.preview(own["id"], "suspend", expected_version=own["version"])


def capture(service, identifier, *, days, revision=0):
    entry = service.entry(identifier)
    return SubmitIntent(identifier, entry['collection']['version'], revision,
                        IdentitySnapshot.from_transport(entry['identity']),
                        ResponseInput('weekdays', days, 'Activity', False), f'availability-response:{uuid4()}')


ALPHA = StudentRow(2, '合成學生甲', '4A', 'roster.demo01@syss.edu.hk')
BETA = StudentRow(3, '合成學生乙', '5B', 'roster.demo02@syss.edu.hk')


def test_reader_activation_from_login_preserves_review_and_history(setup, head_collection):
    import json
    from nicegui_app.persistence.database import database_readiness
    from nicegui_app.persistence.models import TeacherReaderRevisionRecord
    from nicegui_app.services.member_portal import activation_review
    from nicegui_app.services.teacher_readers import validate
    from roster_core.command_identity import operation_fingerprint

    workflow, head, _ = head_collection
    teachers = head.teacher_readers()
    email = 'roster-reader@example.test'
    review = teachers.preview(str(uuid4()), expected_version=0, action='grant', name='合成老師',
                              email=email, target_account_id=None, reason='')
    grant = teachers.apply(review=review['review'], fingerprint=review['fingerprint'], confirmed=True,
                           command_id='prepare-teacher')
    reader = setup[3](email)
    intent = dict(command_id='activate-teacher', expected_registration=activation_review(reader.status()))
    assert intent['expected_registration'] == 'reader'
    reader.activate(**intent)
    assert database_readiness(workflow.database_path) == 'ok'
    assert reader.activate(**intent)['replayed'] is True
    assert reader.teacher_readers().snapshot()['publications'] == []
    with pytest.raises(PermissionError):
        reader.my_duties()

    with workflow._session() as session:
        record = session.get(TeacherReaderRevisionRecord, (grant['readerId'], 2))
        proof = json.loads(record.document)
        payload = proof['payload']
        assert payload == {'actor': member_subject(email), 'registration': 'reader'}
        # Older web activations recorded the actor alone, despite the reviewed command.
        del payload['registration']
        record.document = json.dumps(proof)
        session.flush()
        validate(session)
        command = session.get(OperationCommandRecord, intent['command_id'])
        command.request_fingerprint = operation_fingerprint('member_activated', {**payload, 'registration': 'member'})
        session.flush()
        with pytest.raises(WorkflowConflictError):
            validate(session)


def prepare(head_collection):
    workflow, head, service = head_collection
    year = service.head_collections()['yearStart']
    identifier = service.create_collection(year, command_id='school-list-questionnaire')['collectionId']
    return StudyRegistration(service, identifier)


def save(registry, *rows):
    preview = registry.preview(rows)
    assert not preview.blocked, preview.effects
    return registry.commit(rows, fingerprint=preview.fingerprint, confirmed=True, command_id='list-' + uuid4().hex)


def activate(student, identifier):
    form = student.availability_collections()
    view = form.entry(identifier)
    assert view['state'] == 'activation_required'
    form.activate(identifier, expected_collection_version=view['collection']['version'],
                  expected_person_version=view['identity']['personVersion'],
                  expected_membership_version=view['identity']['membershipVersion'], command_id='join-' + uuid4().hex)
    return form


def test_registration_and_incoming_head_share_a_single_review(setup, head_collection, monkeypatch):
    from nicegui_app.services.member_portal import activation_review

    workflow, head, service = head_collection
    registry = prepare(head_collection)
    save(registry, ALPHA)
    service.set_collection_open(registry.identifier, expected_version=1, is_open=True, command_id="term-questionnaire")
    portal = setup[3](ALPHA.email)
    original = portal.status()["registration"]
    with workflow._session() as session:
        mailbox = session.scalar(select(MemberEmailRecord).where(MemberEmailRecord.email == ALPHA.email))
        person = session.get(PersonRecord, mailbox.prefect_id)
        student = dict(id=person.id, version=person.version)
    directory = head.memberships()
    year = original["yearStart"] + 1
    term = dict(yearStart=year, startsOn=f"{year}-09-01", endsBefore=f"{year+1}-09-01",
                form="F.5", className="5B", roleCode="head", availableDays=["WEDNESDAY"],
                needsMentoring=False, fixedGeneralDuty="NONE", selectDirectory=False)
    check = directory.preview(student["id"], expected_version=student["version"], values=term)
    assert not check["blockers"]
    directory.enrol(student["id"], expected_version=student["version"], values=term,
                    fingerprint=check["fingerprint"], confirmed=True, reason="", command_id="incoming-head")
    monkeypatch.setenv("SING_YIN_INITIAL_HEAD_SUBJECT", portal._context.principal.subject)
    offer = portal.status()
    form = portal.availability_collections()
    view = form.entry(registry.identifier)
    assert offer["registration"]["openForm"] == registry.identifier
    assert view["activationReview"]["headAppointment"] == offer["headAppointment"]
    assert activation_review(view["activationReview"]) == activation_review(offer)
    assert offer["registration"]["className"] == "4A" and offer["headAppointment"]["className"] == "5B"
    assert not offer["headAppointment"]["active"]
    with pytest.raises(WorkflowConflictError):
        activate(portal, registry.identifier)
    with pytest.raises(WorkflowConflictError):
        portal.activate(command_id="stale-registration", expected_registration=offer["registration"]["fingerprint"])
    with workflow._session() as session:
        assert not session.scalar(select(MemberAccountRecord).where(MemberAccountRecord.prefect_id == student["id"]))
    args = dict(command_id="reviewed-activation", expected_registration=activation_review(offer))
    result = portal.activate(**args)
    assert portal.activate(**args) == {**result, "replayed": True}
    assert portal.status()["head"] is False
    assert form.entry(registry.identifier)["state"] == "ready"
    with workflow._session() as session:
        assert session.get(MemberAccountRecord, result["accountId"]).authority == "head"


def _school_member(workflow, member, email, subject):
    from nicegui_app.access_context import PageContext
    from nicegui_app.member_identity import federated_subject
    from nicegui_app.services.member_portal import MemberPortal

    current = member(email)._context.principal
    issuer = 'https://school.example.test'
    principal = replace(current, identity_issuer=issuer, identity_subject=subject,
                        verified_mailbox=current.subject, subject=federated_subject(issuer, subject),
                        provider_token_issued_at=int(datetime.now().timestamp()) - 5)
    return MemberPortal(workflow, PageContext.create(principal), identity_guard=lambda p: p.require_active())


def test_first_mailbox_commit_can_be_checked_without_resubmitting(setup, monkeypatch):
    from nicegui_app.services.command_outcome import failure_outcome

    workflow, operator, _, member = setup
    person = admin(workflow).create_prefect(PrefectInput(name_zh='合成首任', form='F.4', class_name='4A',
        role_code='head', available_days=()), command_id='first-head-fixture')
    identity, email = person['id'], 'first-head@example.test'
    review = operator.preview_member_email(identity, email, expected_version=person['version'])

    def lost_reply(_):
        raise OSError('synthetic interruption after commit')

    monkeypatch.setattr(workflow, '_settle_command_backup', lost_reply)
    with pytest.raises(OSError) as caught:
        operator.save_member_email(identity, email, expected_version=person['version'],
            preview_fingerprint=review['fingerprint'], confirmed=True, command_id='first-head-mailbox')
    outcome = failure_outcome(caught.value)
    assert outcome.evidence == 'committed' and outcome.receipt['provisioned']
    for _ in range(2):
        detail = operator.setup_person(identity)
        assert detail['status'] == 'mailbox_saved' and detail['email'] == email
        assert detail['bindingBackup'] == {'backupPolicyVersion': 2, 'backupStatus': 'not_required'}
        assert 'first-head-mailbox' not in str(detail)
    with pytest.raises(PermissionError):
        member(email).setup_person(identity)
    with workflow._session() as session:
        assert session.scalar(select(func.count()).select_from(OperationCommandRecord).where(
            OperationCommandRecord.operation_type == 'member_email_provisioned')) == 1
        assert session.get(MemberEmailRecord, identity).command_id == 'first-head-mailbox'
        assert session.scalar(select(MemberAccountRecord)) is None


def test_first_binding_checks_school_address_before_saving(setup, monkeypatch):
    from nicegui_app.access_context import AccessMode, PageContext, Principal
    from nicegui_app.member_identity import SchoolLoginEmailError
    from nicegui_app.services.member_portal import MemberPortal

    workflow, _, _, _ = setup
    operator = MemberPortal(workflow, PageContext.create(Principal(AccessMode.LOCAL_MAINTENANCE, 'local-console')),
                            identity_guard=lambda p: p.require_active())
    monkeypatch.delenv('SING_YIN_E2E_RUN_ID', raising=False)
    person = admin(workflow).create_prefect(PrefectInput(name_zh='合成首任', form='F.4', class_name='4A',
        role_code='head', available_days=()), command_id='initial-preparation')
    args = {'expected_version': person['version']}
    for index, email in enumerate(('typo@syss.edu.hkk', 'typo@syss.edu.hk.example.org', 'local@example.test')):
        with pytest.raises(SchoolLoginEmailError):
            operator.preview_member_email(person['id'], email, **args)
        with pytest.raises(SchoolLoginEmailError):
            operator.provision_email(person['id'], email, command_id=f'bad-initial-{index}', **args)
    with workflow._session() as session:
        assert session.get(MemberEmailRecord, person['id']) is None
    for domain in ('syss.edu.hk', 'singyin.edu.hk'):
        review = operator.preview_member_email(person['id'], f' Simulated@{domain.upper()} ', **args)
        assert review['email'] == 'simulated@' + domain


def test_designated_school_login_waits_for_head_role_before_creating_account(setup, monkeypatch):
    workflow, _, add, member = setup
    email = 'simulated.appointment@syss.edu.hk'
    person = add('合成首任', email)
    first = _school_member(workflow, member, email, 'appointed')
    assert first.status() == {'status': 'eligible'}
    monkeypatch.setenv('SING_YIN_INITIAL_HEAD_SUBJECT', first._context.principal.subject)

    assert first.status() == {'status': 'unavailable', 'setupRequired': True}
    with pytest.raises(WorkflowConflictError):
        first.activate(command_id='stale-member-screen', expected_registration='member')
    with workflow._session() as session:
        assert not session.scalar(select(func.count()).select_from(MemberAccountRecord))
        assert not session.scalar(select(func.count()).select_from(LoginIdentityRecord))
        assert session.get(OperationCommandRecord, 'stale-member-screen') is None

    corrected = PrefectInput(name_zh='合成首任', form='F.4', class_name='4A', role_code='head',
                             available_days=('MONDAY', 'TUESDAY', 'WEDNESDAY'))
    admin(workflow).update_prefect(person['id'], corrected, expected_version=person['version'],
                                   command_id='correct-head-role')
    appointment = first.status()['headAppointment']
    assert appointment['active'] and appointment['name'] == '合成首任'
    args = dict(command_id='appointed-head', expected_registration=appointment['fingerprint'])
    created = first.activate(**args)
    assert first.activate(**args) == {**created, 'replayed': True}
    assert first.security().page()['systemAdministrator']
    with workflow._session() as session:
        assert session.scalar(select(func.count()).select_from(MemberAccountRecord)) == 1
        assert session.scalar(select(func.count()).select_from(LoginIdentityRecord)) == 1


def test_first_school_head_can_retry_after_sign_in_is_matched(setup, monkeypatch):
    workflow, _, add, member = setup
    email = 'simulated.initial@syss.edu.hk'
    add('合成首任', email, 'head')
    first = _school_member(workflow, member, email, 'initial')
    for index, configured in enumerate(('', member_subject(email))):
        monkeypatch.setenv('SING_YIN_INITIAL_HEAD_SUBJECT', configured)
        assert first.status() == {'status': 'unavailable', 'setupRequired': True}
        with pytest.raises(WorkflowConflictError):
            first.activate(command_id=f'premature-{index}', expected_registration='member')
    with workflow._session() as session:
        assert not session.scalar(select(func.count()).select_from(MemberAccountRecord))
        assert not session.scalar(select(func.count()).select_from(LoginIdentityRecord))

    monkeypatch.setenv('SING_YIN_INITIAL_HEAD_SUBJECT', first._context.principal.subject)
    review = first.status()['headAppointment']
    first.activate(command_id='matched-initial', expected_registration=review['fingerprint'])
    assert first.status()['head']

    # An incumbent can still review and authorise a second Head through succession.
    second_email = 'simulated.second@syss.edu.hk'
    add('合成接任', second_email, 'head')
    second = _school_member(workflow, member, second_email, 'second')
    assert second.status() == {'status': 'eligible'}
    second.activate(command_id='second-login', expected_registration='member')
    assert not second.status()['head']


def test_initial_head_reviews_current_appointment_before_first_sign_in(setup, monkeypatch):
    workflow, _, add, member = setup
    email = 'simulated.team@syss.edu.hk'
    add('合成隊長', email, 'head')
    head = _school_member(workflow, member, email, 'synthetic-principal')
    principal = head._context.principal
    monkeypatch.setenv('SING_YIN_INITIAL_HEAD_SUBJECT', principal.subject)
    assert 'headAppointment' not in member(email).status()
    review = head.status()['headAppointment']
    assert review['active'] and (review['name'], review['className']) == ('合成隊長', '4A')
    assert date.fromisoformat(review['start']) <= date.fromisoformat(review['end'])

    monkeypatch.delenv('SING_YIN_INITIAL_HEAD_SUBJECT')
    with pytest.raises(WorkflowConflictError):
        head.activate(command_id='head-changed', expected_registration=review['fingerprint'])
    with workflow._session() as session:
        assert not session.scalar(select(func.count()).select_from(MemberAccountRecord))

    monkeypatch.setenv('SING_YIN_INITIAL_HEAD_SUBJECT', principal.subject)
    assert head.status()['headAppointment'] == review
    with pytest.raises(WorkflowConflictError):
        head.activate(command_id='ordinary-screen', expected_registration='member')
    args = dict(command_id='head-first-login', expected_registration=review['fingerprint'])
    result = head.activate(**args)
    assert result['replayed'] is False
    assert head.activate(**args) == {**result, 'replayed': True} and head.status()['head']
    with workflow._session() as session:
        assert session.scalar(select(func.count()).select_from(MemberAccountRecord)) == 1
        assert session.scalar(select(func.count()).select_from(LoginIdentityRecord)) == 1


def test_head_must_still_have_access_when_a_private_read_returns(head_collection, monkeypatch):
    workflow, head, service = head_collection
    identifier = prepare(head_collection).identifier
    year = service.head_collections()['yearStart']
    team = head.memberships()
    checks = (
        lambda: service.recheck_head_access(None, year),
        lambda: service.recheck_head_access(identifier),
        team.recheck_head_access,
        lambda: team.recheck_head_access(classification=True),
    )
    for check in checks:
        assert check() is True
    with pytest.raises(PermissionError):
        service.recheck_head_access(None, year + 1)

    monkeypatch.setattr(workflow, '_now', lambda: datetime(year + 1, 9, 1, 9))
    for check in checks:
        with pytest.raises(PermissionError):
            check()


def test_fifty_students_single_operation_and_no_preassigned_days(setup, head_collection):
    workflow, head, service = head_collection
    register = prepare(head_collection)
    identifier = register.identifier
    rows = tuple(StudentRow(n + 1, '合成' + chr(0x4e00 + n), f'{3+n%4}A', f'roster.demo{n}@syss.edu.hk')
                 for n in range(50))
    preview = register.preview(rows)
    assert preview.count == 50 and preview.effects == ('new',) * 50
    previous = service.expected(identifier)['expectedCount']
    assert setup[3](rows[0].email).status()['status'] == 'unmatched'
    with pytest.raises(PermissionError):
        setup[3](rows[0].email).activate(command_id='no-preview-activation')
    params = dict(fingerprint=preview.fingerprint, confirmed=True, command_id='one-import')
    result = register.commit(rows, **params)
    assert result['added'] == 50 and not result['replayed']
    assert register.commit(rows, **params)['replayed']
    assert register.preview(rows).effects == ('listed',) * 50
    assert service.expected(identifier)['expectedCount'] == previous + 50
    with workflow._session() as session:
        evidence = session.get(OperationCommandRecord, 'one-import')
        assert '@' not in evidence.result_json
        assert not session.scalar(select(AvailabilityChangeRecord.sequence).where(
            AvailabilityChangeRecord.command_id == 'one-import'))
        assert session.scalar(select(func.count()).select_from(MemberEmailRecord).where(
            MemberEmailRecord.command_id == 'one-import')) == 50
        assert session.scalar(select(func.count()).select_from(MemberAccountRecord)) == 1
        assert not session.scalar(select(PrefectAvailabilityRecord.prefect_id).join(MemberEmailRecord,
            MemberEmailRecord.prefect_id == PrefectAvailabilityRecord.prefect_id).where(
            MemberEmailRecord.command_id == 'one-import'))
    student = setup[3](rows[0].email)
    assert student.status()['registration']['openForm'] is None
    service.set_collection_open(identifier, expected_version=1, is_open=True, command_id='open-list-questionnaire')
    assert student.status()['registration']['openForm'] == identifier
    form = activate(student, identifier)
    assert not student.status()['head']
    with pytest.raises(PermissionError):
        StudyRegistration(form, identifier).preview((BETA,))
    with pytest.raises(PermissionError):
        StudyRegistration(form, identifier).commit(rows, **params)
    receipt = form.submit(capture(form, identifier, days=('THURSDAY',)))
    assert receipt['committed'] and service.expected(identifier)['receivedCount'] == 1
    with workflow._session() as session:
        assert list(session.scalars(select(PrefectAvailabilityRecord.day).where(
            PrefectAvailabilityRecord.membership_id == receipt['membershipId']))) == ['THURSDAY']


def test_listed_prefect_keeps_confirmed_days_while_a_change_is_pending(setup, head_collection):
    from nicegui_app.services.publication_types import ApprovalAttestation
    from nicegui_app.services.questionnaire_availability import scheduling_status
    from roster_policy.configurable import ApprovedUnavailable, ScheduleExceptions

    workflow, _, service = head_collection
    registry = prepare(head_collection)
    result = save(registry, ALPHA)
    year = result['yearStart']
    service.set_collection_open(registry.identifier, expected_version=1, is_open=True, command_id='open-for-change')
    form = activate(setup[3](ALPHA.email), registry.identifier)
    days = ('MONDAY', 'WEDNESDAY')
    response = form.submit(capture(form, registry.identifier, days=days))
    assert response['application']['status'] == 'applied'
    operator = admin(workflow)
    operator.initialize_policy(year, command_id='import-policy')
    start = date(year, 9, 1)
    monday = start + timedelta(days=(-start.weekday()) % 7)
    draft = operator.create_dated_weekly_draft(year, 1, monday, command_id='import-draft')
    closed = tuple(ApprovedUnavailable(cell.key, f'example-{n}') for n, cell in enumerate(draft.snapshot.draft.cells)
                   if cell.state == 'vacant')
    ready = operator.revise_dated_exceptions(draft.snapshot.schedule_id, ScheduleExceptions(unavailable=closed),
                                             expected_version=1, command_id='close-unfilled').snapshot
    approvals = tuple(ApprovalAttestation(cell.seat, cell.approval_reference, 'Closure', 'School') for cell in closed)
    issued = operator.publish_dated_draft(ready.schedule_id, expected_draft_version=ready.version,
                                          approvals=approvals, command_id='import-publish').snapshot
    pending = form.submit(capture(form, registry.identifier, revision=1, days=('FRIDAY',)))
    assert pending['application']['status'] == 'pending'
    with workflow._session() as session:
        status = scheduling_status(session, response['membershipId'])
        assert status['state'] == 'application_pending' and status['automaticEligible']
        assert status['recurringSource']['days'] == list(days)
    assert operator.publication_snapshot(issued.identity) == issued

    # Joining later grants home access but does not retroactively deliver a notice.
    save(registry, BETA)
    member = setup[3](BETA.email)
    activate(member, registry.identifier)
    identity = issued.identity.value
    from unittest.mock import patch
    from roster_core import publication
    with patch.object(publication, '_decode_publication', wraps=publication._decode_publication) as decode:
        linked = member.publication_landing(identity)
    assert decode.call_count == 1  # Notice checks and the team link share the same revision.
    assert linked['status'] == 'empty' and linked['duties'] == []
    assert linked['roster'] == member.home_snapshot()['latestPublishedRoster']
    assert member.publication_duties([identity])[identity]['status'] == 'unavailable'
    assert member.publication_landing('ROSTER-' + 'f' * 32)['status'] == 'unavailable'


def test_only_listed_students_can_register_through_both_entry_points(setup, head_collection):
    workflow, local, add, member = setup
    add(ALPHA.name, ALPHA.email)
    outside = member(ALPHA.email)
    registry = prepare(head_collection)
    snapshot = outside.availability_collections().entry(registry.identifier)
    save(registry, BETA)
    assert snapshot['state'] == 'activation_required'
    pending = registry.collections.expected(registry.identifier, query=ALPHA.name)['items']
    assert len(pending) == 1 and pending[0]['access'] == 'not_listed'
    assert outside.status()['status'] == 'unmatched'
    assert outside.availability_collections().entry(registry.identifier)['state'] == 'denied'
    with pytest.raises(PermissionError):
        outside.activate(command_id='not-on-list')
    with pytest.raises(PermissionError):
        outside.availability_collections().activate(registry.identifier, expected_person_version=1,
            expected_collection_version=1, expected_membership_version=1, command_id='no-stale-activation')
    assert registry.preview((ALPHA, BETA)).effects == ('include', 'listed')
    save(registry, ALPHA, BETA)
    outside.activate(command_id='now-allowed')
    assert outside.status()['status'] == 'active'
    assert not outside.status()['head']
    assert registry.preview((replace(ALPHA, name=BETA.name),)).blocked


@pytest.mark.parametrize('bad', [replace(BETA, email=ALPHA.email), replace(BETA, email='staff@example.org'),
                                 replace(BETA, name=ALPHA.name, class_name=ALPHA.class_name)])
def test_block_whole_batch_when_one_row_is_unsafe(head_collection, setup, bad):
    registry = prepare(head_collection)
    rows = (ALPHA, bad)
    preview = registry.preview(rows)
    assert preview.blocked
    with pytest.raises(WorkflowConflictError):
        registry.commit(rows, confirmed=True, fingerprint=preview.fingerprint, command_id='failed-list')
    assert setup[3](ALPHA.email).status()['status'] == 'unmatched'


def test_review_rechecked_inside_write_and_existing_data_preserved(setup, head_collection):
    workflow, local, add, member = setup
    person = admin(workflow).create_prefect(PrefectInput(name_zh=ALPHA.name, form='F.4', class_name='4A',
        role_code='study_prefect', available_days=('MONDAY',)), command_id='existing-student')
    registry = prepare(head_collection)
    old = registry.preview((ALPHA, BETA))
    registry.collections.set_collection_open(registry.identifier, expected_version=1, is_open=True,
                                              command_id='questionnaire-changed')
    with pytest.raises(WorkflowConflictError):
        registry.commit((ALPHA, BETA), fingerprint=old.fingerprint, confirmed=True, command_id='changed-review')
    assert member(BETA.email).status()['status'] == 'unmatched'
    assert registry.preview((ALPHA,)).effects == ('match',)
    save(registry, ALPHA)
    member(ALPHA.email).activate(command_id='existing-login')
    with workflow._session() as session:
        assert session.get(MemberEmailRecord, person['id']).email == ALPHA.email
        assert session.scalar(select(PrefectAvailabilityRecord.day).where(
            PrefectAvailabilityRecord.prefect_id == person['id'])) == 'MONDAY'
        account = session.scalar(select(MemberAccountRecord).where(MemberAccountRecord.prefect_id == person['id']))
        account.status = 'suspended'
        session.commit()
    assert registry.preview((ALPHA,)).effects == ('protected',)
    assert member(ALPHA.email).status()['status'] == 'unavailable'
    assert registry.preview((replace(ALPHA, email=BETA.email),)).blocked


def test_midyear_departure_keeps_own_response_and_requires_review_on_reimport(
        setup, head_collection, monkeypatch):
    from roster_core.collaboration_policy import CollaborationPolicy

    workflow, head, service = head_collection
    head.save_head_policy(CollaborationPolicy(timezone='Asia/Hong_Kong'), expected_revision=0,
                          command_id='school-timezone')
    year = service.head_collections()['yearStart']
    clock = datetime(year, 11, 2, 15, 59, 59)
    monkeypatch.setattr(workflow, '_now', lambda: clock)
    registry = prepare(head_collection)
    save(registry, ALPHA)
    identifier = registry.identifier
    service.set_collection_open(identifier, expected_version=1, is_open=True, command_id='open-before-departure')
    form = activate(setup[3](ALPHA.email), identifier)
    assert form.submit(capture(form, identifier, days=('MONDAY',)))['application']['status'] == 'applied'
    with workflow._session() as session:
        person, term, version = session.execute(
            select(TeamMembershipRecord.person_id, TeamMembershipRecord.membership_id,
                   TeamMembershipRecord.membership_version)
            .join(MemberEmailRecord, MemberEmailRecord.prefect_id == TeamMembershipRecord.person_id)
            .where(MemberEmailRecord.email == ALPHA.email)
        ).one()

    departure = head.departures()
    details = dict(expected_version=version, ends_before=date(year, 11, 3).isoformat(), authority='team_head')
    preview = departure.preview(term, **details)
    departure.end_membership(term, **details, fingerprint=preview['fingerprint'], reason='',
                             confirmed=True, command_id='leave-before-review')
    assert not form.entry(identifier).get('appointmentEnded')
    assert registry.preview((ALPHA, BETA)).effects == ('listed', 'new')
    edit = capture(form, identifier, days=('FRIDAY',), revision=1)
    clock += timedelta(seconds=1)

    with pytest.raises(WorkflowConflictError):
        form.submit(edit)
    assert form.entry(identifier)['appointmentEnded']
    assert form.entry(identifier)['response']['revision'] == 1
    progress = service.expected(identifier)
    assert progress['historicalCount'] == 1
    assert progress['applicationPendingCount'] == 0
    batch = registry.preview((ALPHA, BETA))
    assert batch.blocked and batch.effects == ('departed', 'new')
    save(registry, BETA)
    assert service.head_response(identifier, person)['historical']


def test_prior_questionnaire_link_keeps_the_receipt_but_cannot_change_the_old_year(setup, head_collection, monkeypatch):
    workflow, _, service = head_collection
    registry = prepare(head_collection)
    save(registry, ALPHA)
    identifier = registry.identifier
    service.set_collection_open(identifier, expected_version=1, is_open=True, command_id='open-ending-year')
    form = activate(setup[3](ALPHA.email), identifier)
    first = capture(form, identifier, days=('MONDAY',))
    assert form.submit(first)['responseRevision'] == 1
    edit = capture(form, identifier, days=('FRIDAY',), revision=1)
    following = service.head_collections()['yearStart'] + 1
    monkeypatch.setattr(workflow, '_now', lambda: datetime(following, 9, 1, 9))

    with pytest.raises(WorkflowConflictError):
        form.submit(edit)
    previous = form.entry(identifier)
    assert previous['state'] == 'closed' and previous['appointmentEnded']
    assert previous['response']['weekdays'] == ['MONDAY']
    assert not next(q for q in form.own_collections() if q.collection_id == identifier).is_open
    assert form.submit(first)['replayed']
    assert form.lookup(identifier, first.command_id, captured_intent=first)['receipt']['responseRevision'] == 1


def test_renewal_uses_same_person_and_verified_login_with_fresh_availability(setup, head_collection):
    workflow, local, add, member = setup
    existing = add(ALPHA.name, ALPHA.email)
    student = member(ALPHA.email)
    student.activate(command_id='last-year-member')
    with workflow._session() as session:
        person = session.get(PersonRecord, existing['id'])
        login = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == member_subject(ALPHA.email)))
        old_login = login.id
        old = session.scalar(select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == person.id))
        old_id = old.membership_id
        old.year_start -= 1
        old.starts_on = date(old.year_start, 9, 1)
        old.ends_before = date(old.year_start + 1, 9, 1)
        session.commit()
    registry = prepare(head_collection)
    promoted = replace(ALPHA, class_name='5C')
    changed = registry.preview((replace(promoted, email='example.after@syss.edu.hk'),))
    assert changed.same_name_rows == (promoted.number,) and changed.effects == ('new',)
    original = registry.preview((promoted,))
    assert original.effects == ('renew',) and not original.same_name_rows
    save(registry, promoted)
    later = registry.preview((replace(ALPHA, class_name='5D', email='example.after@syss.edu.hk'),))
    assert later.effects == ('new',) and later.same_name_rows == (ALPHA.number,)
    assert student.status()['status'] == 'active'
    with workflow._session() as session:
        assert session.get(LoginIdentityRecord, old_login).subject == member_subject(ALPHA.email)
        profiles = list(session.scalars(select(TeamMembershipRecord).where(
            TeamMembershipRecord.person_id == existing['id']).order_by(TeamMembershipRecord.year_start)))
        assert [(p.class_name, p.is_current) for p in profiles] == [('4A', False), ('5C', True)]
        days = session.scalars(select(PrefectAvailabilityRecord.membership_id).where(
            PrefectAvailabilityRecord.prefect_id == existing['id']))
        assert set(days) == {old_id}


def test_pending_renewal_can_correct_only_a_listed_imported_address(setup, head_collection, monkeypatch):
    workflow, head, service = head_collection
    _, _, add, member = setup
    add('原有隊員', BETA.email)
    registry = prepare(head_collection)
    year = service.head_collections()['yearStart']
    save(registry, ALPHA)
    directory = head.memberships()
    leader = next(p for p in directory.people() if p['id'] == head.security().page()['boundPersonId'])
    term = dict(yearStart=year+1, startsOn=f'{year+1}-09-01', endsBefore=f'{year+2}-09-01',
                form='F.5', className='5B', roleCode='head', availableDays=[], needsMentoring=False,
                fixedGeneralDuty='NONE', selectDirectory=True)
    preview = directory.preview(leader['id'], expected_version=leader['version'], values=term)
    assert not preview['blockers']
    directory.enrol(leader['id'], expected_version=leader['version'], values=term,
                    fingerprint=preview['fingerprint'], confirmed=True, reason='', command_id='next-term')
    monkeypatch.setattr(workflow, '_now', lambda: datetime(year+1, 9, 2, 10))
    next_term = service.create_collection(year+1, command_id='next-collection')['collectionId']
    current = StudyRegistration(service, next_term)
    returning = replace(ALPHA, class_name='5C')
    independent = replace(BETA, name='原有隊員', class_name='5D')
    assert save(current, returning, independent)['effects'] == {'renew': 2}

    revised = replace(returning, email='example.revised@syss.edu.hk')
    assert current.preview((replace(independent, email='example.after@syss.edu.hk'),)).blocked
    review = current.preview((revised,))
    assert review.corrections == ((2, ALPHA.email),)
    current.commit((revised,), fingerprint=review.fingerprint, confirmed=True, confirm_corrections=True,
                   command_id='next-correction')
    assert member(ALPHA.email).status()['status'] == 'unmatched'
    assert member(revised.email).status()['registration']['className'] == '5C'


def test_correction_requires_confirmation_and_closes_old_mailbox(setup, head_collection):
    workflow, local, add, member = setup
    registry = prepare(head_collection)
    save(registry, ALPHA)
    old = member(ALPHA.email).availability_collections()
    identifier = registry.identifier
    before = old.entry(identifier)
    invitation = member(ALPHA.email).status()['registration']
    assert (invitation['name'], invitation['className']) == (ALPHA.name, ALPHA.class_name)
    correction = replace(ALPHA, email='example.revised@syss.edu.hk')
    review = registry.preview((correction,))
    assert review.corrections == ((2, ALPHA.email),)
    assert review.effects == ('correct',)
    with pytest.raises(WorkflowConflictError):
        registry.commit((correction,), fingerprint=review.fingerprint, confirmed=True, command_id='not-checked')
    assert old.entry(identifier)['state'] == 'activation_required'
    receipt = registry.commit((correction,), fingerprint=review.fingerprint, confirmed=True,
                              confirm_corrections=True, command_id='checked')
    assert receipt['effects'] == {'correct': 1}
    assert old.entry(identifier)['state'] == 'denied'
    assert member(ALPHA.email).status()['status'] == 'unmatched'
    new = member(correction.email)
    assert new.availability_collections().entry(identifier)['identity'] == before['identity']
    assert registry.preview((correction,)).effects == ('listed',)
    # Reusing an address cannot turn an old activation preview into another student's account.
    save(registry, replace(BETA, email=ALPHA.email))
    reused = member(ALPHA.email)
    with pytest.raises(WorkflowConflictError):
        reused.activate(command_id='previous-invitation', expected_registration=invitation['fingerprint'])
    fresh = reused.status()['registration']
    assert fresh['name'] == BETA.name
    result = reused.activate(command_id='new-invitation', expected_registration=fresh['fingerprint'])
    assert result['status'] == 'active'
    assert reused.activate(command_id='new-invitation', expected_registration=fresh['fingerprint'])['replayed']
    with pytest.raises(WorkflowConflictError):
        old.activate(identifier, expected_collection_version=before['collection']['version'],
                     expected_person_id=before['identity']['personId'],
                     expected_membership_id=before['identity']['membershipId'],
                     expected_person_version=before['identity']['personVersion'],
                     expected_membership_version=before['identity']['membershipVersion'], command_id='old-review')
    activate(new, identifier)
    assert registry.preview((replace(correction, email='example.after@syss.edu.hk'),)).blocked


def test_first_activation_cancels_an_open_mailbox_correction(setup, head_collection):
    workflow, local, add, member = setup
    registry = prepare(head_collection)
    save(registry, ALPHA)
    corrected = replace(ALPHA, email='example.corrected@syss.edu.hk')
    review = registry.preview((corrected,))
    member(ALPHA.email).activate(command_id='activated-in-between')
    with pytest.raises(WorkflowConflictError):
        registry.commit((corrected,), fingerprint=review.fingerprint, confirmed=True, confirm_corrections=True,
                        command_id='no-rebinding')
    assert member(ALPHA.email).status()['status'] == 'active'
    assert member(corrected.email).status()['status'] == 'unmatched'


def test_previous_lead_cannot_open_registration_for_an_unlisted_current_student(setup, head_collection):
    from nicegui_app.services.member_registration import registration_offer
    workflow, _, add, member = setup
    identity = add(ALPHA.name, ALPHA.email)
    registry = prepare(head_collection)
    save(registry, BETA)
    with workflow._session() as session:
        current = session.scalar(select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == identity['id']))
        previous = current.year_start - 1
        session.add(TeamMembershipRecord(person_id=identity['id'], year_start=previous, form='F.3', class_name='3A',
            role_code='assistant_head', starts_on=date(previous, 9, 1), ends_before=date(previous + 1, 9, 1),
            active=True, is_current=False))
        session.commit()
    with workflow._session() as session:
        assert registration_offer(session, session.get(MemberEmailRecord, identity['id']), year=previous) is None
    assert member(ALPHA.email).status()['status'] == 'unmatched'


def test_home_uses_dated_membership_after_directory_selection_changes(setup, head_collection):
    workflow, _, _, member = setup
    registry = prepare(head_collection)
    save(registry, ALPHA)
    with workflow._session() as session:
        person = session.scalar(select(PersonRecord).where(PersonRecord.name_zh == ALPHA.name))
        current = session.scalar(select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == person.id))
        current.is_current = False
        session.commit()
    student = member(ALPHA.email)
    review = student.status()['registration']
    assert student.availability_collections().entry(registry.identifier)['state'] == 'activation_required'
    student.activate(command_id='dated-appointment', expected_registration=review['fingerprint'])
    assert student.status()['status'] == 'active'


def test_head_can_pause_scheduling_without_disabling_an_account(setup, head_collection):
    from datetime import timedelta
    from nicegui_app.services.effective_availability import resolve

    workflow, head, _ = head_collection
    person = setup[2]('測試暫停', 'pause@example.test')['id']
    prefect = setup[3]('pause@example.test')
    prefect.activate(command_id='activate-prefect')
    original = prefect.my_availability()
    state = head.head_person_availability(person)['scheduling']
    key = state['membershipId']
    with workflow._session() as session:
        start = session.get(TeamMembershipRecord, key).starts_on
        monday = start + timedelta(days=(-start.weekday()) % 7)

    def can_receive_duty():
        with workflow._session() as session:
            people = workflow._active_prefects(session, dates=(monday,), exclude_paused=True)
            return any(row.id == person for row in people)

    def availability(profile):
        with workflow._session() as session:
            return resolve(session, team_id='study_prefects', rule_profile=profile,
                           baselines={person: ()}, dates=[monday]).decisions[0]

    assert availability('weekly').allowed and availability('cp').allowed
    pause = dict(membership_id=key, expected_revision=0, paused=True, command_id='pause-once')
    with pytest.raises(PermissionError):
        prefect.set_head_scheduling_paused(person, **pause)
    with pytest.raises(WorkflowConflictError):
        head.set_head_scheduling_paused(person, **dict(pause, membership_id='different-year'))
    saved = head.set_head_scheduling_paused(person, **pause)
    assert not saved['replayed'] and head.set_head_scheduling_paused(person, **pause)['replayed']
    assert prefect.status()['status'] == 'active'
    assert prefect.my_availability() == dict(original, schedulingPaused=True)
    assert not can_receive_duty()
    assert [row['id'] for row in head.head_availability_people(paused_only=True)['items']] == [person]
    for profile in ('weekly', 'cp'):
        decision = availability(profile)
        assert not decision.allowed and decision.blocker == 'scheduling_paused'
    head.set_head_scheduling_paused(person, membership_id=key, expected_revision=1,
                                    paused=False, command_id='resume-once')
    with pytest.raises(WorkflowConflictError):
        head.set_head_scheduling_paused(person, **dict(pause, command_id='stale-screen'))
    assert head.set_head_scheduling_paused(person, **pause)['replayed']
    assert not head.head_availability_people(paused_only=True)['items']
    assert can_receive_duty()
    assert prefect.my_availability() == original
    assert availability('weekly').allowed and availability('cp').allowed


@pytest.mark.parametrize("resume", [False, True], ids=["pause", "resume"])
def test_restoring_an_older_backup_keeps_the_latest_scheduling_choice(setup, head_collection, resume):
    from nicegui_app.persistence.models import AuditEventRecord
    from nicegui_app.services.effective_availability import SCHEDULING_CHANGE

    workflow, head, _ = head_collection
    person = setup[2]("測試復原", "restore@example.test")["id"]
    prefect = setup[3]("restore@example.test")
    prefect.activate(command_id="activate")
    membership = head.head_person_availability(person)["scheduling"]["membershipId"]
    if resume:
        head.set_head_scheduling_paused(person, membership_id=membership, expected_revision=0,
                                        paused=True, command_id="initial-pause")
    backup = workflow.create_verified_maintenance_backup(purpose="release_update")
    checksum = workflow.verify_backup(backup)["sha256"]
    change = dict(membership_id=membership, expected_revision=int(resume), paused=not resume,
                  command_id="latest-choice")
    saved = head.set_head_scheduling_paused(person, **change)

    workflow.restore_backup(backup, expected_sha256=checksum)

    assert head.head_person_availability(person)["scheduling"] == saved["scheduling"]
    assert bool(prefect.my_availability().get("schedulingPaused")) is not resume
    assert prefect.status()["status"] == "active"
    assert head.set_head_scheduling_paused(person, **change)["replayed"]
    with workflow._session() as session:
        commands = session.scalars(select(AuditEventRecord.command_id).where(
            AuditEventRecord.event_type == SCHEDULING_CHANGE)).all()
        assert commands.count("latest-choice") == 1 and len(commands) == 1 + int(resume)


def test_changed_exchange_still_allows_a_decline_or_withdrawal():
    from nicegui_app.services.member_request_actions import request_actions

    invitation = dict(status="WAITING_RECIPIENT", role="recipient", recheck="changed")
    assert request_actions(invitation) == ["decline"]
    assert request_actions(dict(invitation, role="applicant")) == ["withdraw"]
    assert request_actions(dict(invitation, status="WAITING_HEAD"), head=True) == ["reject"]
    assert request_actions(dict(invitation, status="AWAITING_PUBLICATION", proposal={})) == []


@pytest.fixture
def school_year_boundary(setup, monkeypatch):
    from roster_core.collaboration_policy import CollaborationPolicy

    workflow, local, add, member = setup
    clock = [datetime(2027, 8, 31, 15, 59, 59)]
    monkeypatch.setattr(workflow, "_now", lambda: clock[0])
    add("合成首席", "term@example.test", "head")
    monkeypatch.setenv("SING_YIN_INITIAL_HEAD_SUBJECT", member_subject("term@example.test"))
    head = member("term@example.test")
    head.activate(command_id="join-term")
    head.save_head_policy(CollaborationPolicy(timezone="Asia/Hong_Kong"), expected_revision=0, command_id="zone")
    return clock, admin(workflow), local


def test_import_requires_review_again_after_midnight(school_year_boundary):
    clock, op, _ = school_year_boundary
    p = PrefectInput(name_zh="合成新隊員", form="F.3", class_name="3B", role_code="study_prefect", available_days=())
    preview = op.preview_prefect_import([p], identity_choices=["create"])
    clock[0] = datetime(2027, 8, 31, 16)
    with pytest.raises(WorkflowConflictError, match="preview changed"):
        op.import_prefects([p], identity_choices=["create"], identity_fingerprint=preview["fingerprint"], command_id="stale")
    assert len(op.prefects()) == 1
    fresh = op.preview_prefect_import([p], identity_choices=["create"])
    imported = op.import_prefects([p], identity_choices=["create"], identity_fingerprint=fresh["fingerprint"], command_id="fresh")
    assert imported[0]["yearStart"] == 2027


def test_new_person_uses_the_same_year_as_membership(school_year_boundary):
    clock, op, _ = school_year_boundary
    clock[0] = datetime(2027, 8, 31, 16)
    p = PrefectInput(name_zh="合成新隊員", form="F.3", class_name="3B", role_code="study_prefect", available_days=())
    assert op.create_prefect(p, command_id="new-pupil")["yearStart"] == 2027


def test_explicit_appointment_distinguishes_terms(school_year_boundary):
    clock, op, local = school_year_boundary
    p = PrefectInput(name_zh="合成接任人", form="F.5", class_name="5A", role_code="head", year_start=2027, available_days=())
    assert op.directory_school_year() == 2026
    appoint = op.create_prefect(p, command_id="new-head")
    with pytest.raises(WorkflowConflictError, match="different work"):
        op.create_prefect(replace(p, year_start=2026), command_id="new-head")
    clock[0] = datetime(2027, 8, 31, 16)
    assert op.directory_school_year() == 2027
    assert op.create_prefect(p, command_id="new-head") == appoint
    details = local.setup_person(appoint["id"])
    email = local.preview_member_email(appoint["id"], "new@example.test", expected_version=appoint["version"])
    assert all(x["yearStart"] == 2027 and x["roleCode"] == "head" for x in (details, email))
