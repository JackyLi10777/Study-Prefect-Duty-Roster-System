"""Optional, Head-initiated email for a single current Study Prefects publication.

No queue consumer, no historical replay and no duplicate copy of a student's
schedule or mailbox in the journal. Only the authenticated sender reads those.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import os
from urllib.parse import urlsplit

from sqlalchemy import and_, select

from roster_core.notification_delivery_policy import canonical, digest
from roster_core.publication import PublicationId, effective_occupancy
from roster_policy.configurable import row_for_seat
from nicegui_app.persistence.models import (
    LoginIdentityRecord as Login, MemberAccountRecord as Account, MemberEmailRecord as Email,
    OperationCommandRecord as Command, PublicationCurrentRecord as Current,
    PublicationOccupancyRecord as Occupancy, PublicationRevisionRecord as Revision,
    TeamMembershipRecord as Team, PersonRecord as Person,
)
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.member_communications import configured_member_origin
from nicegui_app.services.member_home import _occupancy_key, _occupancy_key_from_fact
from nicegui_app.services.notification_smtp import (
    SmtpTlsConfig, SmtpTlsTransport, SmtpDeliveryFailure, SmtpDeliveryRejected, _mailbox,
)
from nicegui_app.services.roster_presentation import roster_location_label
from nicegui_app.services.study_exception_scope import plan_in_year
from nicegui_app.services.workflow_types import WorkflowConflictError


@dataclass(frozen=True)
class RosterSender:
    issuer: str
    smtp: SmtpTlsConfig


def configured_sender():
    """Opt in only on a commissioned origin with its own approved identity provider."""
    env = os.environ
    if (env.get('SING_YIN_ROSTER_MAIL') != 'head-v1'
            or env.get('SING_YIN_REQUIRE_GATEWAY_PRINCIPAL') != '1'
            or env.get('SING_YIN_LOCAL_MAINTENANCE', '0') != '0'
            or any(env.get(key) for key in ('AVAILABILITY_DEV_ORIGINS', 'SING_YIN_TEST_URL',
                                            'SING_YIN_VERIFICATION_RUN_CONFIG'))):
        return None
    origin = configured_member_origin()
    try:
        issuer = env['SING_YIN_ROSTER_MAIL_ISSUER'].strip()
        if not origin or not issuer.startswith('https://') or not urlsplit(issuer).hostname:
            return None
        return RosterSender(issuer, SmtpTlsConfig(
            host=env['SING_YIN_ROSTER_SMTP_HOST'], port=int(env.get('SING_YIN_ROSTER_SMTP_PORT', '465')),
            sender=env['SING_YIN_ROSTER_MAIL_FROM'], private_inbox_url=origin + '/members',
            username=env['SING_YIN_ROSTER_SMTP_USER'], password=env['SING_YIN_ROSTER_SMTP_PASSWORD'],
            tls_mode=env.get('SING_YIN_ROSTER_SMTP_TLS', 'implicit')))
    except (KeyError, ValueError, SmtpDeliveryFailure):
        # An incomplete mail configuration must not interrupt normal publication.
        return None


class _RosterTransport(SmtpTlsTransport):
    def __init__(self, config, *, subject, recipient_for, before_data):
        super().__init__(config, recipient_for=recipient_for, before_data=before_data)
        self.subject = subject

    def _compose(self, message, payload):
        message['Subject'] = self.subject
        message.set_content(payload)


def _mailboxes(session, year, sender, person=None):
    """One join for the team. Directory entries alone never grant delivery."""
    day = member_business_time(session).membership_date
    statement = (select(Team, Account, Email, Login, Person.name_zh)
        .join(Person, Person.id == Team.person_id)
        .outerjoin(Account, and_(Account.prefect_id == Team.person_id, Account.status == 'active',
                                 Account.account_kind == 'member'))
        .outerjoin(Email, Email.prefect_id == Team.person_id)
        .outerjoin(Login, and_(Login.account_id == Account.id, Login.email == Email.email,
                             Login.mailbox_subject == Email.subject, Login.bound.is_(True),
                             Login.enabled.is_(True), Login.verified_at.is_not(None)))
        .where(Team.team_id == 'study_prefects', Team.year_start == year, Team.active.is_(True),
               Team.starts_on <= day, Team.ends_before > day))
    if person is not None:
        statement = statement.where(Team.person_id == person)
    people, labels = {}, {}
    for member, account, email, login, name in session.execute(statement):
        labels[member.person_id] = (name, member.class_name)
        value = None
        if login is not None and (not sender or login.issuer == sender.issuer):
            try:
                address = _mailbox(email.email)
            except SmtpDeliveryRejected:
                pass
            else:
                binding = digest(canonical([member.membership_id, member.membership_version, email.command_id,
                    account.id, account.version, login.id, login.version, login.issuer, address]))
                value = address, binding
        people[member.person_id] = value
    return people, labels


def _duties(session, publication):
    """Read the same effective occupancy as My duties, never the draft or a prior assignee."""
    records = session.scalars(select(Occupancy).where(Occupancy.schedule_id == publication.identity.value)).all()
    expected = {_occupancy_key_from_fact(fact) for fact in effective_occupancy((publication,))}
    if (any(row.team_id != 'study_prefects' for row in records)
            or {_occupancy_key(row) for row in records} != expected):
        raise WorkflowConflictError('The published assignments need review.')
    seats = {(cell.key.duty_date, cell.key.business.value, cell.key.seat_index): cell.key
             for cell in publication.plan.cells}
    duties = defaultdict(list)
    for record in sorted(records, key=lambda r: (r.duty_date, r.start_minute, r.business, r.seat_index)):
        key = seats[record.duty_date, record.business, record.seat_index]
        row = row_for_seat(publication.plan.schedule, key)
        label = roster_location_label(row.business, row.business_name, row.room, custom_display=row.custom_display,
                                      weekly=record.mode == 'weekly')
        day = record.duty_date
        duties[record.person_id].append(
            f'{day.day}/{day.month}（{"一二三四五六日"[day.weekday()]}） {row.service.start}–{row.service.end}\n{label}')
    return duties


def _body(dates, version, lines, url):
    first, last = dates[0], dates[-1]
    period = f'{first.year}年{first.month}月{first.day}日'
    if last != first:
        if first.year != last.year:
            period += f'至{last.year}年{last.month}月{last.day}日'
        elif first.month != last.month:
            period += f'至{last.month}月{last.day}日'
        else:
            period += f'至{last.day}日'
    intro = f'{period}（第{version}版）'
    if lines:
        intro += '\n\n你的當值安排\n' + '\n\n'.join(lines)
    return intro + '\n\n登入服事經緯查看最新安排\n' + url


def _key(identity, version, person, mode):
    return digest(canonical(['roster-mail/1', identity, version, person, mode]))


def _result_key(key):
    return digest('roster-mail-result/' + key)


def _history(session, keys, source_hash):
    """A reserved message with no provable result cannot be tried a second time."""
    current = {key: key for key in keys}
    states = {}
    while current:
        rows = {row.command_id: row for row in session.scalars(select(Command).where(
            Command.command_id.in_([item for key in current.values() for item in (key, _result_key(key))])))}
        retry = {}
        for original, key in current.items():
            claim, result = rows.get(key), rows.get(_result_key(key))
            if claim is None and result is None:
                states[original] = (key, 'retry' if key != original else 'ready')
                continue
            outcome = 'unknown'
            if (claim and claim.operation_type == 'roster_mail_intent' and claim.status == 'committed'
                    and json.loads(claim.result_json).get('source') == source_hash
                    and result and result.operation_type == 'roster_mail_result' and result.status == 'committed'):
                outcome = json.loads(result.result_json)['outcome']
            if outcome == 'failed':
                # A definite refusal can be re-reviewed. It never triggers an automatic retry.
                retry[original] = digest('roster-mail-retry/' + key)
            else:
                states[original] = (key, 'accepted' if outcome == 'accepted' else 'unknown')
        current = retry
    return states


class RosterEmail:
    def __init__(self, portal):
        self.portal = portal
        self.workflow = portal._workflow

    def _head(self, session):
        if self.portal._study_scope.selection is not None:
            raise PermissionError('Switch to your own Head account first.')
        return self.portal._study_head(session)

    def _plan(self, identity, version, mode):
        if mode not in ('assigned', 'team') or type(version) is not int:
            raise ValueError('Choose an audience and a published version.')
        sender = self.workflow.roster_mail
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor, year = self._head(session)
            publication_id = PublicationId(identity)
            source = self.workflow._read_publication(session, publication_id)
            if not plan_in_year(source.plan, year):
                raise PermissionError('Choose a published roster in the current school year.')
            if source.version != version or source.status != 'published':
                raise WorkflowConflictError('Review the latest published version.')
            source_hash = digest(session.get(Revision, (identity, version)).document)
            people, labels = _mailboxes(session, year, sender)
            duties = _duties(session, source)
            audience = sorted(duties if mode == 'assigned' else people)
            history = _history(session, [_key(identity, version, person, kind)
                                for person in audience for kind in ('assigned', 'team')], source_hash)
        other = 'team' if mode == 'assigned' else 'assigned'
        origin = configured_member_origin()
        url = sender.smtp.private_inbox_url if sender else (origin + '/members' if origin else '（網站連結尚未設定）')
        # Only the Head sees which exceptions need follow-up. Names and
        # classes stay out of email content, command receipts and the outbox.
        for member in source.plan.people:
            if member.id in duties:
                labels.setdefault(member.id, (member.name, member.class_name))
        follow_up = defaultdict(list)
        messages, counts = {}, Counter()
        dates = source.plan.schedule.dates
        sample = None
        for person in audience:
            key, state = history[_key(identity, version, person, mode)]
            other_state = history[_key(identity, version, person, other)][1]
            lines = duties[person] if mode == 'assigned' else ()
            body = _body(dates, version, lines, url)
            if sample is None:
                sample = body
            # Personal mail already includes the common link. An explicit personal
            # follow-up is useful after link-only mail, never the other way around.
            if state == 'accepted' or (mode == 'team' and other_state == 'accepted'):
                counts['accepted'] += 1
            elif 'unknown' in (state, other_state):
                counts['unknown'] += 1
                follow_up['unknown'].append(labels[person])
            elif not people.get(person):
                counts['missing'] += 1
                follow_up['missing'].append(labels[person])
            else:
                if other_state == 'accepted':
                    counts['overlap'] += 1
                if state == 'retry':
                    counts['retry'] += 1
                    follow_up['retry'].append(labels[person])
                messages[person] = (key, people[person], body, other_state)
        approved = bool(sender and actor.identity.issuer == sender.issuer and sender.issuer != 'synthetic')
        subject = 'Study Prefect duty roster' if version == 1 else 'Updated Study Prefect duty roster'
        fingerprint = digest(canonical([source_hash, mode, actor.evidence(), url, subject,
            sender.smtp.sender if approved else None, counts, [(key, endpoint[1], digest(body), other_state)
                for key, endpoint, body, other_state in messages.values()]]))
        preview = dict(dates=dates, version=version, mode=mode, total=len(audience), ready=len(messages),
            missing=counts['missing'], accepted=counts['accepted'], unknown=counts['unknown'],
            retry=counts['retry'], overlap=counts['overlap'], enabled=approved,
            subject=subject, sample=sample, fingerprint=fingerprint,
            followUp={k: sorted(v, key=lambda item: (item[1], item[0])) for k, v in follow_up.items()})
        return preview, messages, actor.evidence(), source_hash

    def preview(self, identity, version, mode='assigned'):
        return self._plan(identity, version, mode)[0]

    def send(self, identity, version, mode, *, fingerprint, confirmed):
        if confirmed is not True:
            raise ValueError('Confirm the reviewed audience before sending.')
        preview, messages, authority, source_hash = self._plan(identity, version, mode)
        if not preview['enabled']:
            raise PermissionError('Email is not enabled for this identity provider.')
        if preview['fingerprint'] != fingerprint:
            raise WorkflowConflictError('Review the current audience before sending.')
        sender = self.workflow.roster_mail
        outcomes = Counter()
        other = 'team' if mode == 'assigned' else 'assigned'
        for person, (key, endpoint, body, other_state) in messages.items():
            # The only database writes are short commands. No SMTP wait holds a DB lock.
            def validate(session):
                actor, year = self._head(session)
                if (sender is not self.workflow.roster_mail or actor.evidence() != authority
                        or _mailboxes(session, year, sender, person)[0].get(person) != endpoint):
                    raise WorkflowConflictError('Review the current identity and mailbox.')
                pointer = session.get(Current, identity)
                if (pointer is None or pointer.version != version
                        or digest(session.get(Revision, (identity, version)).document) != source_hash):
                    raise WorkflowConflictError('Review the current version.')

            def reserve(session):
                validate(session)
                # Two Heads can confirm different audiences at the same time.
                # Check the other claim inside the same write as this reservation.
                alternate = _key(identity, version, person, other)
                if _history(session, (alternate,), source_hash)[alternate][1] != other_state:
                    raise WorkflowConflictError('Another notification was submitted. Review the remaining recipients.')
                return {'source': source_hash, 'mode': mode, 'endpoint': endpoint[1]}

            claim = self.portal._observed_command('roster_mail_intent', key,
                {'source': source_hash, 'mode': mode, 'endpoint': endpoint[1], 'body': digest(body)}, reserve, head=True)
            if claim['replayed'] or claim['backupStatus'] == 'pending':
                break

            def before_data(*_):
                with self.workflow.maintenance.serialized_operation(), self.workflow._session() as session:
                    self.workflow._assert_business_write_admitted('roster_mail_send')
                    self.workflow._begin_consistent_read(session)
                    validate(session)
                    if session.get(Command, key) is None or session.get(Command, _result_key(key)):
                        raise WorkflowConflictError('The delivery intent is no longer current.')

            transport = _RosterTransport(sender.smtp, subject=preview['subject'],
                                         recipient_for=lambda *_: endpoint[0], before_data=before_data)
            halt = False
            try:
                transport.accept(key, body)
                outcome = 'accepted'
            except SmtpDeliveryFailure as error:
                outcome = 'unknown' if error.outcome == 'unknown' else 'failed'
                # Don't repeat a broken connection, TLS or login for the entire team.
                halt = not error.code.startswith('smtp_recipient_')
            receipt = self.portal._observed_command('roster_mail_result', _result_key(key),
                {'intent': key, 'outcome': outcome}, lambda _: {'outcome': outcome}, head=True)
            outcomes[outcome] += 1
            if halt or receipt['backupStatus'] == 'pending':
                break
        return dict(accepted=outcomes['accepted'], failed=outcomes['failed'], unknown=outcomes['unknown'],
                    remaining=len(messages) - sum(outcomes.values()))
