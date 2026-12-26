"""Head-reviewed, year-specific Study Prefect list and first sign-in."""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from uuid import uuid4

from sqlalchemy import or_, select

from nicegui_app.member_identity import member_subject
from nicegui_app.persistence.models import (
    LoginIdentityRecord, LoginTransferRecord, MemberAccountRecord, MemberEmailRecord,
    OperationCommandRecord, PersonMergeRecord, PersonRecord, PersonSourceMappingRecord, PrefectRecord, TeacherReaderRecord,
    TeamMembershipRecord,
)
from nicegui_app.services.directory_identity import membership_on, school_year_fields
from nicegui_app.services.directory_import import digest
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.workflow_types import PrefectInput, WorkflowConflictError
from nicegui_app.utils.prefect_import_limits import MAX_IMPORT_ROWS
from nicegui_app.utils.registration_list import StudentRow
from roster_core.command_identity import normalize_command_id

_OPERATION = 'study_registration_imported'
CHANGES = ('new', 'renew', 'match', 'include', 'correct')
UNCHANGED = ('listed', 'active')


def _namespace(year):
    return f'study-registration:{year}'


def listed_mailboxes(session, year):
    mapping = PersonSourceMappingRecord
    return dict(session.execute(select(mapping.source_key, mapping.person_id).where(
        mapping.namespace == _namespace(year))).all())


def registration_offer(session, mailbox, *, year=None):
    """Both sign-up screens use today's appointment, regardless of directory or form selection."""
    if mailbox is None:
        return None
    today = member_business_time(session).membership_date
    current = school_year_fields(today)['year_start']
    person_id = mailbox.prefect_id
    member = membership_on(session, person_id, on=today)
    if member is not None and member.active and member.role_code in ('head', 'assistant_head'):
        return {'status': 'eligible'}
    if member is None and session.scalar(select(TeamMembershipRecord.membership_id).where(
            TeamMembershipRecord.person_id == person_id, TeamMembershipRecord.team_id == 'study_prefects',
            TeamMembershipRecord.role_code == 'head', TeamMembershipRecord.active.is_(True),
            TeamMembershipRecord.starts_on > today).limit(1)):
        # Preparing the next Head's login does not confer current operational authority.
        return {'status': 'eligible'}

    mapping = PersonSourceMappingRecord
    managed = session.scalar(select(mapping.source_key).where(mapping.namespace == _namespace(current)).limit(1))
    if managed:
        if year not in (None, current) or member is None or not member.active:
            return None
        entry = session.get(mapping, (_namespace(current), mailbox.subject))
        if entry is None or entry.person_id != person_id:
            return None
        # Bind the confirmation to the reviewed person and mailbox, including corrections.
        fingerprint = digest([person_id, member.version, member.membership_id, member.membership_version,
                              member.name_zh, member.class_name, mailbox.subject, mailbox.command_id, entry.command_id])
        return {'status': 'eligible', 'registration': {
            'name': member.name_zh, 'className': member.class_name, 'yearStart': current, 'fingerprint': fingerprint}}

    # Previously imported mailboxes do not become general invitations in another year.
    if session.scalar(select(OperationCommandRecord.command_id).where(
            OperationCommandRecord.command_id == mailbox.command_id, OperationCommandRecord.operation_type == _OPERATION)):
        return None
    if year is not None:
        # A pre-provisioned form still checks its specific appointment in selected_membership.
        if year != current and session.scalar(select(mapping.source_key).where(
                mapping.namespace == _namespace(year)).limit(1)):
            return None
        return {'status': 'eligible'}
    profile = member if member is not None else session.get(PrefectRecord, person_id)
    return {'status': 'eligible'} if profile is not None and profile.active else None


@dataclass(frozen=True)
class _Decision:
    effect: str
    person: str | None = None
    version: int | None = None
    membership: str | None = None
    membership_version: int | None = None
    previous_email: str | None = None
    source_version: int | None = None
    source_command: str | None = None


@dataclass(frozen=True)
class ListPreview:
    effects: tuple[str, ...]
    fingerprint: str
    corrections: tuple[tuple[int, str], ...]
    same_name_rows: tuple[int, ...] = ()

    @property
    def count(self):
        return sum(effect in CHANGES for effect in self.effects)

    @property
    def blocked(self):
        return any(effect not in CHANGES + UNCHANGED for effect in self.effects)


def _inputs(rows):
    if (type(rows) is not tuple or not 1 <= len(rows) <= MAX_IMPORT_ROWS
            or any(type(r) is not StudentRow or type(r.number) is not int or r.number < 1
                   or any(type(v) is not str for v in (r.name, r.class_name, r.email)) for r in rows)):
        raise ValueError('Use a reviewed school list.')
    return digest([asdict(r) for r in rows])


class StudyRegistration:
    def __init__(self, collections, identifier):
        self.collections = collections
        self.identifier = identifier
        self.workflow = collections.workflow

    def _inspect(self, session, rows):
        actor, context = self.collections._head_context(session, self.identifier)
        year = context.year_start
        today = member_business_time(session).membership_date
        values = _inputs(rows)
        emails = Counter(r.email for r in rows)
        pairs = Counter((r.name, r.class_name) for r in rows)
        names = {r.name for r in rows}
        # Restrict reads to this batch. No per-student login or mailbox queries.
        m, acc, login = TeamMembershipRecord, MemberAccountRecord, LoginIdentityRecord
        mail, mapping = MemberEmailRecord, PersonSourceMappingRecord
        mailbox = {b.email: b for b in session.scalars(select(mail).where(mail.email.in_(emails)))}
        listed = {row.source_key: row for row in session.scalars(
            select(mapping).where(mapping.namespace == _namespace(year)))}
        included = {entry.person_id for entry in listed.values()}
        people = {p.id: p for p in session.scalars(select(PersonRecord).where(or_(
            PersonRecord.name_zh.in_(names), PersonRecord.id.in_([b.prefect_id for b in mailbox.values()]))))}
        accounts = {a.prefect_id: a for a in session.scalars(select(acc).where(acc.prefect_id.in_(people)))}
        mapped = {b.prefect_id: b for b in session.scalars(select(mail).where(mail.prefect_id.in_(people)))}
        addresses = set(emails) | {b.email for b in mapped.values()}
        logins = defaultdict(list)
        for identity in session.scalars(select(login).where(login.email.in_(addresses))):
            logins[identity.email].append(identity)
        teachers = set(session.scalars(select(TeacherReaderRecord.email).where(TeacherReaderRecord.email.in_(addresses))))
        # A renewal records a new list entry, but keeps the original invitation.
        # Both entries must refer to the same person and email before correction.
        imports = set(session.execute(
            select(mapping.command_id, mapping.person_id, mapping.source_key)
            .join(OperationCommandRecord, OperationCommandRecord.command_id == mapping.command_id)
            .where(mapping.person_id.in_(people), mapping.namespace.startswith('study-registration:'),
                   OperationCommandRecord.operation_type == _OPERATION, OperationCommandRecord.status == 'committed')
        ).all())
        transfers = set(session.scalars(select(LoginTransferRecord.login_id).where(
            LoginTransferRecord.login_id.in_([i.id for items in logins.values() for i in items]),
            LoginTransferRecord.status == 'pending')))
        merged = set(session.scalars(select(PersonMergeRecord.source_id).where(
            PersonMergeRecord.source_id.in_(people), PersonMergeRecord.active.is_(True))))
        current, previous, candidates = {}, {}, defaultdict(list)
        last_year = set()
        for item in session.scalars(select(m).where(m.person_id.in_(people), m.team_id == 'study_prefects')):
            # Promoting a member ends their old term, but later batches should still see the name warning.
            if item.year_start == year - 1 and item.person_id not in merged:
                last_year.add(people[item.person_id].name_zh)
            if item.year_start == year:
                current[item.person_id] = item
                candidates[people[item.person_id].name_zh, item.class_name].append(item.person_id)
            elif item.is_current:
                previous[item.person_id] = item

        def decide(row):
            issue = row.issue()
            if issue:
                return _Decision(issue)
            if emails[row.email] > 1:
                return _Decision('duplicate_email')
            pair = (row.name, row.class_name)
            if pairs[pair] > 1:
                return _Decision('duplicate_person')
            subject = member_subject(row.email)
            address = mailbox.get(row.email)
            identities = logins[row.email]
            owner = listed.get(subject)
            if (row.email in teachers or any(not i.bound or not i.enabled or i.id in transfers
                                              or i.mailbox_subject != subject for i in identities)):
                return _Decision('protected')
            if address is None:
                if owner or identities:
                    return _Decision('protected')
                same = candidates[pair]
                if not same:
                    return _Decision('new')
                if len(same) != 1 or same[0] in accounts:
                    return _Decision('conflict')
                person_id = same[0]
            else:
                person_id = address.prefect_id
                if address.subject != subject or owner and owner.person_id != person_id:
                    return _Decision('conflict')
            person = people[person_id]
            account = accounts.get(person_id)
            if (person_id in merged or account and (account.status != 'active' or account.account_kind != 'member')
                    or account and (not identities or any(i.account_id != account.id for i in identities))
                    or identities and not account):
                return _Decision('protected')
            if person.name_zh != row.name or any(pid != person_id for pid in candidates[pair]):
                return _Decision('conflict')
            appointment = current.get(person_id)
            if appointment is None:
                old = previous.get(person_id)
                if (owner or old is None or old.year_start >= year or old.ends_before > school_year_fields(today, year)['starts_on']
                        or not old.active or old.role_code != 'study_prefect' or account and account.authority != 'member'):
                    return _Decision('protected')
                return _Decision('renew', person_id, person.version, old.membership_id, old.membership_version)
            if (address and owner and appointment.active and appointment.role_code == 'study_prefect'
                    and appointment.class_name == row.class_name and appointment.ends_before <= today):
                return _Decision('departed')
            if not appointment.active or not appointment.starts_on <= today < appointment.ends_before:
                return _Decision('protected')
            if appointment.class_name != row.class_name:
                return _Decision('conflict')
            if appointment.role_code != 'study_prefect':
                return _Decision('active' if account and identities else 'protected')
            if not address:
                prior = mapped.get(person_id)
                if prior:
                    source = listed.get(prior.subject)
                    # An imported invitation can be corrected before any login exists.
                    # Existing accounts and independently authorised mailboxes are never reassigned.
                    if (not source or source.person_id != person_id or prior.subject != member_subject(prior.email)
                            or (source.command_id, person_id, prior.subject) not in imports
                            or (prior.command_id, person_id, prior.subject) not in imports
                            or prior.email in emails or prior.email in teachers or logins[prior.email]):
                        return _Decision('conflict')
                    return _Decision('correct', person_id, person.version, appointment.membership_id,
                                     appointment.membership_version, prior.email, source.version, prior.command_id)
                if person_id in included:
                    return _Decision('conflict')
                effect = 'match'
            elif owner:
                effect = 'listed'
            else:
                effect = 'include'
            return _Decision(effect, person_id, person.version, appointment.membership_id, appointment.membership_version)

        plan = tuple(decide(r) for r in rows)
        # A new address and class cannot establish continuity by name alone.
        same_names = tuple(r.number for r, d in zip(rows, plan, strict=True)
                           if d.effect == 'new' and r.name in last_year)
        fingerprint = digest({'collection': context.to_transport(), 'actor': actor.evidence(),
                              'input': values, 'decisions': [asdict(d) for d in plan],
                              'sameNames': same_names})
        corrections = tuple((r.number, d.previous_email) for r, d in zip(rows, plan, strict=True) if d.previous_email)
        return ListPreview(tuple(d.effect for d in plan), fingerprint, corrections, same_names), plan, year

    def preview(self, rows):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._inspect(session, rows)[0]

    def commit(self, rows, *, fingerprint, confirmed, command_id, confirm_corrections=False):
        if confirmed is not True or type(fingerprint) is not str or len(fingerprint) != 64:
            raise ValueError('Confirm the reviewed school list.')
        command_id = normalize_command_id(command_id)
        payload = {'collectionId': self.identifier, 'input': _inputs(rows), 'review': fingerprint,
                   'confirmCorrections': confirm_corrections is True}

        def authorize(session):
            self.collections._head_context(session, self.identifier)

        def apply(session):
            preview, plan, year = self._inspect(session, rows)
            if (preview.fingerprint != fingerprint or preview.blocked or not preview.count
                    or preview.corrections and confirm_corrections is not True):
                raise WorkflowConflictError('Review the current school list again.')
            clock = member_business_time(session)
            renewals, changes = [], []
            for row, decision in zip(rows, plan, strict=True):
                if decision.effect in UNCHANGED:
                    continue
                if decision.effect in ('new', 'renew'):
                    item = PrefectInput(name_zh=row.name, form='F.' + row.class_name[0], class_name=row.class_name,
                                        role_code='study_prefect', available_days=(), year_start=year)
                    self.workflow._validate_prefect_input(item)
                    if decision.effect == 'new':
                        person = self.workflow._new_prefect_record(session, item)
                        session.add(person)
                        person_id = person.id
                    else:
                        person_id = decision.person
                        person = session.get(PersonRecord, person_id)
                        previous = session.get(TeamMembershipRecord, decision.membership)
                        previous.is_current = False
                        previous.membership_version += 1
                        person.version += 1
                        person.updated_at = clock.utc_now
                        renewals.append((person, item))
                else:
                    person_id = decision.person
                changes.append((row, decision.effect, person_id))
            session.flush()
            for person, item in renewals:
                session.add(TeamMembershipRecord(membership_id=str(uuid4()), person_id=person.id,
                    team_id='study_prefects', **school_year_fields(clock.membership_date, year), is_current=True,
                    role_code='study_prefect', form=item.form, class_name=item.class_name))
            session.flush()
            # An imported name is not a questionnaire answer. Do not record five
            # unavailability decisions for someone who has not replied yet.
            for row, effect, person_id in changes:
                subject = member_subject(row.email)
                if effect == 'correct':
                    address = session.get(MemberEmailRecord, person_id)
                    source = session.get(PersonSourceMappingRecord, (_namespace(year), address.subject))
                    source.source_key, source.command_id = subject, command_id
                    source.version += 1
                    address.subject, address.email, address.command_id = subject, row.email, command_id
                    continue
                if effect in ('new', 'match'):
                    session.add(MemberEmailRecord(prefect_id=person_id, email=row.email,
                                                  subject=subject, command_id=command_id))
                session.add(PersonSourceMappingRecord(namespace=_namespace(year), source_key=subject,
                                                      person_id=person_id, command_id=command_id))
            return {'collectionId': self.identifier, 'yearStart': year, 'added': preview.count,
                    'unchanged': len(rows) - preview.count, 'effects': dict(Counter(preview.effects))}

        return self.collections.portal._observed_command(_OPERATION, command_id, payload, apply,
                                                         study_head=True, authorize_before_claim=authorize)
