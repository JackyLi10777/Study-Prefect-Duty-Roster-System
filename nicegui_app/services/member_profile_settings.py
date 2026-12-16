"""Annual contacts and experience classification through the sole command owner."""
import json
from sqlalchemy import func, select
from nicegui_app.persistence.models import (PersonRecord, TeamMembershipRecord, MemberAccountRecord,
    HeadContactRevisionRecord, HeadContactCurrentRecord, MembershipClassificationRevisionRecord,
    AvailabilityResponseRevisionRecord, OperationCommandRecord)
from nicegui_app.persistence.member_profile_settings import profile_settings_are_valid
from nicegui_app.services.member_authorization import resolve_actor, has_verified_login, member_business_time
from nicegui_app.services.directory_identity import school_year_fields
from nicegui_app.services.command_outcome import CommandOutcome
from nicegui_app.services.workflow_types import WorkflowConflictError
from roster_core.member_profile_settings import (canonical, fingerprint, contact_values, classification_reason,
    automatic_classification, effective_classification, settings_receipt, CONTACT_OPERATION, CLASSIFICATION_OPERATION)
from roster_core.command_identity import normalize_command_id


def require_settings_integrity(session):
    # Reuse the caller's consistent/serialized transaction; never open another DB.
    connection = session.connection().connection.driver_connection
    if not profile_settings_are_valid(connection):
        raise WorkflowConflictError('Profile setting history or command evidence is incomplete.')


def classification_in_session(session, membership):
    return classifications_in_session(session, membership.team_id, membership.year_start,
        {membership.membership_id: membership.person_id})[membership.membership_id]


def classifications_in_session(session, team_id, year_start, people):
    """Read classification evidence once for one authorised page of membership IDs."""
    if not people:
        return {}
    require_settings_integrity(session)
    m = TeamMembershipRecord
    history = {}
    for row in session.execute(select(m.membership_id, m.person_id, m.year_start).where(
            m.team_id == team_id, m.person_id.in_(tuple(people.values())), m.year_start < year_start)):
        history.setdefault(row.person_id, []).append({'membershipId': row.membership_id,
            'personId': row.person_id, 'teamId': team_id, 'yearStart': row.year_start})
    ids = tuple(people)
    r = AvailabilityResponseRevisionRecord
    first = {}
    for row in session.execute(select(r.membership_id, r.person_id, r.collection_id, r.command_id)
            .join(OperationCommandRecord, OperationCommandRecord.command_id == r.command_id)
            .where(r.membership_id.in_(ids), r.revision == 1, OperationCommandRecord.status == 'committed',
                   OperationCommandRecord.operation_type == 'availability_response_submitted')
            .order_by(r.created_at, r.collection_id)):
        if row.person_id == people[row.membership_id]:
            first.setdefault(row.membership_id, {'collectionId': row.collection_id, 'revision': 1,
                'commandId': row.command_id})
    c = MembershipClassificationRevisionRecord
    latest = select(c.membership_id, func.max(c.revision).label('revision')).where(
        c.membership_id.in_(ids)).group_by(c.membership_id).subquery()
    choices = {row.membership_id: (row.revision, json.loads(row.review)['values']['choice'])
        for row in session.execute(select(c.membership_id, c.revision, c.review).join(latest,
            (c.membership_id == latest.c.membership_id) & (c.revision == latest.c.revision)))}
    result = {}
    for identity, person in people.items():
        basis = automatic_classification(person, team_id, year_start, history.get(person, ()), first.get(identity))
        revision, choice = choices.get(identity, (0, None))
        result[identity] = {'automatic': basis, 'effective': effective_classification(basis, choice),
            'revision': revision, 'manual': choice in ('new', 'returning')}
    return result


def head_contact_in_session(session):
    """Read this year's confirmed Head contact inside the caller's authorised snapshot."""
    require_settings_integrity(session)
    today = member_business_time(session).membership_date
    year = school_year_fields(today)['year_start']
    pointer = session.get(HeadContactCurrentRecord, ('study_prefects', year))
    head = None
    if pointer:
        row = session.get(HeadContactRevisionRecord, ('study_prefects', year, pointer.revision))
        member = session.get(TeamMembershipRecord, row.membership_id)
        account = session.get(MemberAccountRecord, row.actor_account_id)
        verified = session.scalar(select(MemberAccountRecord.id).where(MemberAccountRecord.id == row.actor_account_id,
            has_verified_login()))
        if (account and account.status == 'active' and account.account_kind == 'member' and account.authority == 'head' and verified
                and account.prefect_id == row.person_id and member.active and member.role_code == 'head'
                and member.starts_on <= today < member.ends_before):
            head = {**json.loads(row.review)['values'], 'scope': json.loads(row.review)['scope'], 'revision': row.revision}
    return {'head': head, 'headStatus': 'confirmed' if head else 'awaiting_confirmation', 'yearStart': year}


class MemberProfileSettings:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def _actor(self, session, *, head=False):
        return resolve_actor(session, self.portal._guard(), head=head, require_team=head)

    def _target(self, session, membership_id):
        row = session.get(TeamMembershipRecord, membership_id) if type(membership_id) is str else None
        if row is None or row.team_id != 'study_prefects':
            raise PermissionError('The selected Study Prefects membership is unavailable.')
        return row, session.get(PersonRecord, row.person_id)

    def contacts(self):
        from nicegui_app.contact import operator_contact
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self._actor(session)
            return {'operator': operator_contact(), **head_contact_in_session(session)}

    def contact_snapshot(self):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor = self._actor(session, head=True)
            require_settings_integrity(session)
            m, _ = self._target(session, actor.membership.membership_id)
            pointer = session.get(HeadContactCurrentRecord, (m.team_id, m.year_start))
            row = session.get(HeadContactRevisionRecord, (m.team_id, m.year_start, pointer.revision)) if pointer else None
            return {'scope': self._scope(m), 'revision': pointer.revision if pointer else 0,
                'values': json.loads(row.review)['values'] if row and row.membership_id == m.membership_id and row.actor_account_id == actor.account.id else {'email': '', 'phone': ''}}

    @staticmethod
    def _scope(m):
        return {'teamId': m.team_id, 'yearStart': m.year_start, 'personId': m.person_id, 'membershipId': m.membership_id}

    def _review(self, session, operation, membership_id, expected_revision, values):
        actor = (self._actor(session, head=True) if operation == CONTACT_OPERATION
                 else self.portal._study_head(session)[0])
        require_settings_integrity(session)
        m, person = self._target(session, membership_id)
        if m.year_start != self.portal._study_year(session):
            raise PermissionError("Choose a membership in the current Study Prefects school year.")
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('A reviewed setting revision is required.')
        automatic = None
        if operation == CONTACT_OPERATION:
            if m.membership_id != actor.membership.membership_id:
                raise PermissionError('Save contacts only for your currently authorized Head membership.')
            values = contact_values(**values)
            pointer = session.get(HeadContactCurrentRecord, (m.team_id, m.year_start))
            revision = pointer.revision if pointer else 0
        else:
            if type(values) is not dict or set(values) != {'choice', 'reason'} or values['choice'] not in ('new', 'returning', 'automatic'):
                raise ValueError('Select new, returning or automatic.')
            values = {'choice': values['choice'], 'reason': classification_reason(values['reason'])}
            projection = classification_in_session(session, m)
            revision, automatic = projection['revision'], projection['automatic']
        if revision != expected_revision:
            raise WorkflowConflictError('The setting changed; review its current revision.')
        review = {'scope': self._scope(m), 'actor': actor.evidence(), 'personVersion': person.version,
            'membershipVersion': m.membership_version, 'expectedRevision': revision, 'values': values}
        return {**review, 'automatic': automatic} if automatic is not None else review

    def preview_contact(self, *, expected_revision, email, phone=''):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor = self._actor(session, head=True)
            review = self._review(session, CONTACT_OPERATION, actor.membership.membership_id, expected_revision, {'email': email, 'phone': phone})
            return {'review': review, 'fingerprint': fingerprint(review)}

    def classification(self, membership_id):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, year = self.portal._study_head(session)
            m, person = self._target(session, membership_id)
            if m.year_start != year:
                raise PermissionError("Choose a membership in the selected school year.")
            return {'scope': self._scope(m), 'name': person.name_zh, 'personVersion': person.version, **classification_in_session(session, m)}

    def preview_classification(self, membership_id, *, expected_revision, choice, reason):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            review = self._review(session, CLASSIFICATION_OPERATION, membership_id, expected_revision, {'choice': choice, 'reason': reason})
            return {'review': review, 'fingerprint': fingerprint(review)}

    def save_contact(self, *, review, fingerprint, confirmed, command_id):
        return self._save(CONTACT_OPERATION, review, fingerprint, confirmed, command_id)

    def save_classification(self, *, review, fingerprint, confirmed, command_id):
        return self._save(CLASSIFICATION_OPERATION, review, fingerprint, confirmed, command_id)

    def _save(self, operation, review, checksum, confirmed, command_id):
        outcome = CommandOutcome()
        try:
            if operation not in (CONTACT_OPERATION, CLASSIFICATION_OPERATION):
                raise ValueError('Unsupported profile setting operation.')
            command_id = normalize_command_id(command_id)
            if confirmed is not True or type(review) is not dict or fingerprint(review) != checksum:
                raise ValueError('Confirm the exact reviewed setting.')
            # Detach from the UI's editable data before passing to the command owner.
            review = json.loads(canonical(review))
            principal = self.portal._guard()
            def authorize(session):
                actor = (self._actor(session, head=True) if operation == CONTACT_OPERATION
                         else self.portal._study_head(session)[0])
                if any(actor.evidence()[k] != review['actor'][k] for k in ('accountId', 'identityId', 'membershipId')):
                    raise PermissionError('This intent belongs to a different Head context.')
                m, _ = self._target(session, review['scope']['membershipId'])
                if (self._scope(m) != review['scope'] or m.year_start != self.portal._study_year(session)
                        or operation == CONTACT_OPERATION and actor.membership.membership_id != m.membership_id):
                    raise PermissionError('The exact target membership changed.')
            def action(session):
                current = self._review(session, operation, review['scope']['membershipId'], review['expectedRevision'], review['values'])
                if current != review:
                    raise WorkflowConflictError('The reviewed evidence changed; review again.')
                revision = review['expectedRevision'] + 1
                values = dict(membership_id=review['scope']['membershipId'], person_id=review['scope']['personId'],
                    revision=revision, actor_account_id=review['actor']['accountId'], actor_subject=principal.subject,
                    command_id=command_id, review=canonical(review), created_at=self.workflow._now())
                if operation == CONTACT_OPERATION:
                    team, year = review['scope']['teamId'], review['scope']['yearStart']
                    session.add(HeadContactRevisionRecord(team_id=team, year_start=year, **values))
                    session.flush()
                    pointer = session.get(HeadContactCurrentRecord, (team, year))
                    if pointer is None:
                        session.add(HeadContactCurrentRecord(team_id=team, year_start=year, revision=revision))
                    else:
                        pointer.revision = revision
                else:
                    session.add(MembershipClassificationRevisionRecord(**values))
                return settings_receipt(operation, review, revision)
            return self.portal._command(operation, command_id, {'review': review, 'fingerprint': checksum, 'confirmed': True},
                action, head=operation == CONTACT_OPERATION, study_head=operation == CLASSIFICATION_OPERATION,
                _outcome=outcome, authorize_before_claim=authorize)
        except Exception as error:
            error._command_outcome = outcome
            raise
