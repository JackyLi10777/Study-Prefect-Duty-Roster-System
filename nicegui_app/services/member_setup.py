"""Trusted local first-binding preparation; not account-role administration."""
import hashlib
import json
import os

from sqlalchemy import func, or_, select

from nicegui_app.member_identity import member_subject, new_login_email, normalize_member_email
from nicegui_app.persistence.models import (MemberAccountRecord, MemberEmailRecord, PrefectRecord, LoginIdentityRecord,
    PersonRecord, TeamMembershipRecord, AvailabilityCollectionCurrentRecord, TeacherReaderRecord, OperationCommandRecord)
from nicegui_app.services.workflow_types import WorkflowConflictError


def setup_email(operator, value):
    email = normalize_member_email(value)
    # Reserved test addresses support isolated exercises, never school sign-in.
    isolated = os.getenv('SING_YIN_E2E_ISOLATED') == '1' and os.getenv('SING_YIN_E2E_RUN_ID')
    if email.endswith('.test') and (operator.subject != 'local-console' or isolated):
        return email
    return new_login_email(email, issuer='school')


class MemberMappingError(WorkflowConflictError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def inspect_mapping(session, prefect_id, email, *, expected_version):
    """Used for both read-only review and inside the existing atomic writer."""
    person = session.get(PrefectRecord, prefect_id)
    if person is None or not person.active or type(expected_version) is not int or person.version != expected_version:
        raise WorkflowConflictError("Review the active directory record before provisioning.")
    if session.get(MemberEmailRecord, prefect_id) is not None:
        raise WorkflowConflictError("An identity is already bound; rebinding needs a separate controlled process.")
    if session.scalar(select(MemberAccountRecord.id).where(MemberAccountRecord.prefect_id == prefect_id)) is not None:
        raise WorkflowConflictError("An account already exists; use controlled additional-login binding.")
    if session.scalar(select(MemberEmailRecord.prefect_id).where(MemberEmailRecord.subject == member_subject(email))) is not None:
        raise MemberMappingError("mailbox_in_use")
    if session.scalar(select(TeacherReaderRecord.id).where(TeacherReaderRecord.email == email)) is not None:
        raise MemberMappingError('mailbox_in_use')
    if session.scalar(select(LoginIdentityRecord.id).where(
            LoginIdentityRecord.email == email, LoginIdentityRecord.bound.is_(True))) is not None:
        raise MemberMappingError("mailbox_in_use")
    review = {"id": person.id, "version": person.version, "name": person.name_zh, "form": person.form,
        "className": person.class_name, "yearStart": person.year_start, "roleCode": person.role_code,
        "email": email, "effect": "mailbox_only_not_verified"}
    review["fingerprint"] = hashlib.sha256(json.dumps(review, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    return review


class MemberSetup:
    def __init__(self, portal):
        self.portal = portal

    def _binding_detail(self, session, mailbox):
        """Report the current mapping's backup without replaying the operation."""
        if mailbox is None:
            return {}
        command = session.get(OperationCommandRecord, mailbox.command_id)
        if (command is None or command.status != "committed" or command.operation_type not in
                ("member_email_provisioned", "availability_collection_email_provisioned")):
            return {}
        if self.portal._workflow._decode_operation_receipt(command.result_json).get("provisioned") is not True:
            return {}
        backup = self.portal._workflow._read_command_backup(command.command_id)
        return {"bindingBackup": backup.fields()}

    @staticmethod
    def _collection_page(page, query=''):
        if type(page) is not int or page < 1 or type(query) is not str or len(query) > 100:
            raise ValueError('Invalid collection directory selection.')

    def collection_options(self, *, page=1):
        self.portal._guard(setup=True)
        self._collection_page(page)
        with self.portal._workflow._session() as session:
            self.portal._workflow._begin_consistent_read(session)
            total = session.scalar(select(func.count()).select_from(AvailabilityCollectionCurrentRecord))
            rows = session.scalars(select(AvailabilityCollectionCurrentRecord)
                .order_by(AvailabilityCollectionCurrentRecord.year_start, AvailabilityCollectionCurrentRecord.collection_id)
                .offset((page - 1) * 20).limit(20))
            service = self.portal.availability_collections()
            return {'page': page, 'total': total, 'items': [service._context(session, r.collection_id).to_transport() for r in rows]}

    def _collection_person(self, session, context, person_id):
        from nicegui_app.services.member_availability_collections import selected_membership
        person, member = selected_membership(session, context, person_id)
        mailbox = session.get(MemberEmailRecord, person_id)
        account = session.scalar(select(MemberAccountRecord).where(MemberAccountRecord.prefect_id == person_id))
        status = 'unmapped' if mailbox is None and account is None else 'mailbox_saved' if account is None else (
            'active' if account.status == 'active' else 'unavailable')
        return {'id': person.id, 'personVersion': person.version, 'membershipId': member.membership_id,
            'membershipVersion': member.membership_version, 'name': person.name_zh, 'form': member.form,
            'className': member.class_name, 'mapped': mailbox is not None or account is not None,
            'email': mailbox.email if mailbox else None, 'status': status}

    def collection_person(self, collection_id, person_id):
        self.portal._guard(setup=True)
        with self.portal._workflow._session() as session:
            self.portal._workflow._begin_consistent_read(session)
            context = self.portal.availability_collections()._context(session, collection_id)
            detail = self._collection_person(session, context, person_id)
            return {**detail, **self._binding_detail(session, session.get(MemberEmailRecord, person_id))}

    def collection_directory(self, collection_id, *, query='', page=1, state='all'):
        self.portal._guard(setup=True)
        self._collection_page(page, query)
        if state not in ('all', 'unmapped', 'mapped'):
            raise ValueError('Invalid directory selection.')
        with self.portal._workflow._session() as session:
            self.portal._workflow._begin_consistent_read(session)
            context = self.portal.availability_collections()._context(session, collection_id)
            filters = [TeamMembershipRecord.team_id == 'study_prefects', TeamMembershipRecord.year_start == context.year_start,
                TeamMembershipRecord.active.is_(True)]
            if state != 'all':
                linked = or_(*(select(model.prefect_id).where(model.prefect_id == PersonRecord.id).exists()
                               for model in (MemberEmailRecord, MemberAccountRecord)))
                filters.append(linked if state == 'mapped' else ~linked)
            if query.strip():
                filters.append(or_(*(c.contains(query.strip(), autoescape=True) for c in
                    (PersonRecord.name_zh, PersonRecord.name_en, TeamMembershipRecord.class_name))))
            query_rows = select(PersonRecord.id).join(TeamMembershipRecord, TeamMembershipRecord.person_id == PersonRecord.id).where(*filters)
            # Only authorized, well-formed appointments enter the count as well as the page.
            selected = []
            for person_id in session.scalars(query_rows.order_by(PersonRecord.name_zh, PersonRecord.id)):
                try:
                    selected.append(self._collection_person(session, context, person_id))
                except PermissionError:
                    continue
            return {'collection': context.to_transport(), 'page': page, 'total': len(selected),
                'items': selected[(page - 1) * 20:page * 20]}

    def _inspect_collection_mapping(self, session, identifier, person_id, email, expected_person_version, expected_membership_version):
        from nicegui_app.services.availability_collection_types import positive_version
        from nicegui_app.persistence.availability_collections import canonical
        positive_version(expected_person_version)
        positive_version(expected_membership_version)
        context = self.portal.availability_collections()._context(session, identifier)
        row = self._collection_person(session, context, person_id)
        if (row['personVersion'], row['membershipVersion']) != (expected_person_version, expected_membership_version):
            raise WorkflowConflictError('The selected appointment changed.')
        email = setup_email(self.portal._context.principal, email)
        if row['mapped']:
            raise WorkflowConflictError('Use the controlled existing-binding workflow.')
        if (session.scalar(select(MemberEmailRecord.prefect_id).where(MemberEmailRecord.subject == member_subject(email)))
                or session.scalar(select(TeacherReaderRecord.id).where(TeacherReaderRecord.email == email))
                or session.scalar(select(LoginIdentityRecord.id).where(LoginIdentityRecord.email == email, LoginIdentityRecord.bound.is_(True)))):
            raise MemberMappingError('mailbox_in_use')
        review = {**row, 'collection': context.to_transport(), 'email': email, 'effect': 'mailbox_only_not_verified'}
        return {**review, 'fingerprint': hashlib.sha256(canonical(review).encode('utf-8')).hexdigest()}

    def preview_collection_email(self, collection_id, person_id, email, *, expected_person_version, expected_membership_version):
        self.portal._guard(setup=True)
        with self.portal._workflow._session() as session:
            self.portal._workflow._begin_consistent_read(session)
            return self._inspect_collection_mapping(session, collection_id, person_id, email, expected_person_version, expected_membership_version)

    def save_collection_email(self, collection_id, person_id, email, *, expected_person_version,
                              expected_membership_version, preview_fingerprint, confirmed, command_id):
        from roster_core.command_identity import normalize_command_id
        self.portal._guard(setup=True)
        if confirmed is not True or type(preview_fingerprint) is not str or len(preview_fingerprint) != 64:
            raise ValueError('Review and confirm this first binding.')
        email = normalize_member_email(email)
        command_id = normalize_command_id(command_id)

        def authorize(session):
            context = self.portal.availability_collections()._context(session, collection_id)
            self._collection_person(session, context, person_id)

        def action(session):
            review = self._inspect_collection_mapping(session, collection_id, person_id, email, expected_person_version, expected_membership_version)
            if review['fingerprint'] != preview_fingerprint:
                raise WorkflowConflictError('The mapping preview changed.')
            session.add(MemberEmailRecord(prefect_id=person_id, email=email, subject=member_subject(email), command_id=command_id))
            return {'provisioned': True}

        return self.portal._observed_command('availability_collection_email_provisioned', command_id,
            {'collectionId': collection_id, 'personId': person_id, 'subject': member_subject(email),
             'expectedPersonVersion': expected_person_version, 'expectedMembershipVersion': expected_membership_version,
             'reviewFingerprint': preview_fingerprint}, action, setup=True, authorize_before_claim=authorize)

    def directory(self, *, query="", page=1, state="unmapped"):
        self.portal._guard(setup=True)
        if type(page) is not int or page < 1 or type(query) is not str or len(query) > 120 or state not in {"all", "unmapped", "mapped"}:
            raise ValueError("Invalid directory selection.")
        filters = [PrefectRecord.active.is_(True)]
        if state != "all":
            linked = select(MemberEmailRecord.prefect_id).where(MemberEmailRecord.prefect_id == PrefectRecord.id).correlate(PrefectRecord).exists()
            filters.append(linked if state == "mapped" else ~linked)
        if query.strip():
            filters.append(or_(*(column.contains(query.strip(), autoescape=True) for column in (
                PrefectRecord.name_zh, PrefectRecord.name_en, PrefectRecord.class_name))))
        with self.portal._workflow._session() as session:
            self.portal._workflow._begin_consistent_read(session)
            total = session.scalar(select(func.count()).select_from(PrefectRecord).where(*filters))
            rows = session.execute(select(PrefectRecord.id, PrefectRecord.name_zh, PrefectRecord.version,
                PrefectRecord.form, PrefectRecord.class_name, PrefectRecord.year_start,
                PrefectRecord.role_code, MemberEmailRecord.prefect_id.label("mapped"))
                .outerjoin(MemberEmailRecord, MemberEmailRecord.prefect_id == PrefectRecord.id)
                .where(*filters).order_by(PrefectRecord.name_zh, PrefectRecord.id).offset((page-1)*20).limit(20)).all()
            return {"page": page, "total": total, "items": [{"id": p.id, "name": p.name_zh, "version": p.version,
                "form": p.form, "className": p.class_name, "yearStart": p.year_start,
                "roleCode": p.role_code, "mapped": p.mapped is not None} for p in rows]}

    def person(self, prefect_id):
        self.portal._guard(setup=True)
        with self.portal._workflow._session() as session:
            self.portal._workflow._begin_consistent_read(session)
            person = session.get(PrefectRecord, prefect_id)
            if person is None or not person.active:
                raise WorkflowConflictError("Select an active directory record.")
            mailbox = session.get(MemberEmailRecord, prefect_id)
            account = session.scalar(select(MemberAccountRecord).where(MemberAccountRecord.prefect_id == prefect_id))
            status = "unmapped" if mailbox is None else "mailbox_saved" if account is None else "active" if account.status == "active" else "unavailable"
            return {"id": person.id, "version": person.version, "name": person.name_zh, "form": person.form,
                "className": person.class_name, "yearStart": person.year_start, "roleCode": person.role_code,
                "email": mailbox.email if mailbox else None, "status": status, **self._binding_detail(session, mailbox)}

    def preview(self, prefect_id, email, *, expected_version):
        email = setup_email(self.portal._guard(setup=True), email)
        with self.portal._workflow._session() as session:
            self.portal._workflow._begin_consistent_read(session)
            return inspect_mapping(session, prefect_id, email, expected_version=expected_version)

    def save(self, prefect_id, email, *, expected_version, preview_fingerprint, confirmed, command_id):
        self.portal._guard(setup=True)
        if confirmed is not True or type(preview_fingerprint) is not str or len(preview_fingerprint) != 64:
            raise ValueError("Review and explicitly confirm the mailbox mapping first.")
        return self.portal.provision_email(prefect_id, email, expected_version=expected_version,
            command_id=command_id, preview_fingerprint=preview_fingerprint)
