"""Own-account inbox; reading a notice never consents or applies a request."""
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import re
from sqlalchemy import func, select, tuple_, literal, union_all, text
from sqlalchemy.exc import SQLAlchemyError
from roster_core.notification_state import normalize_selection, transition, public_state
from roster_core.command_identity import normalize_command_id
from nicegui_app.persistence.models import (MemberNotificationRecord, MemberExchangeRecord, PersonNoticeRecord,
    PublicationCurrentRecord, PublicationOccupancyRecord, NotificationStateHistoryRecord, OperationCommandRecord)
from nicegui_app.services.member_authorization import member_business_time, resolve_actor
from nicegui_app.services.workflow_types import WorkflowConflictError


_VIEWS = frozenset(("unread", "all", "needs_action", "archived"))
_ACTIONABLE_REASONS = frozenset((
    "exchange_response_required", "exchange_head_review_required", "exchange_application_required",
    "reciprocal_reconfirmation_required", "reciprocal_return_proposal_required", "availability_head_review_required",
    "exchange_review_needed", "exchange_review_needed_deadline", "exchange_review_needed_context",
    "reciprocal_review_needed_context",
))


def notification_anchor(item):
    notice = f"{item['scope']}:{item['requestId']}:{item['version']}"
    return sha256(notice.encode("ascii")).hexdigest()[:24]


def _visible(source, view):
    query = select(source)
    if view in {"unread", "all"}:
        query = query.where(source.c.archivedAt.is_(None))
    elif view == "archived":
        query = query.where(source.c.archivedAt.is_not(None))
    if view == "unread":
        query = query.where(source.c.readAt.is_(None))
    return query.order_by(source.c.createdAt.desc(), source.c.scope, source.c.requestId, source.c.version.desc())


def _unread_count(session, actor):
    member, person = MemberNotificationRecord, PersonNoticeRecord
    account_count = (select(func.count()).select_from(member)
                     .join(MemberExchangeRecord, MemberExchangeRecord.id == member.request_id)
                     .where(member.account_id == actor.account.id, member.read_at.is_(None),
                            member.archived_at.is_(None)).scalar_subquery())
    person_count = (select(func.count()).select_from(person)
                    .where(person.person_id == actor.person.id, person.read_at.is_(None),
                           person.archived_at.is_(None)).scalar_subquery())
    return session.scalar(select(account_count + person_count))


def _task_rows(projected, order):
    # Just as in the inbox, multiple events pointing to one action occupy one slot.
    by_action = {}
    for item in projected:
        if item["needsAction"]:
            by_action.setdefault(item["actionHref"], item)
    rows = list(by_action.values())
    if order == "deadline":
        # Ties keep the original newest-first order; unverified deadlines stay last.
        rows.sort(key=lambda item: ("actionDeadline" not in item, item.get("actionDeadline", {}).get("utc", "")))
    return rows


def timestamp(value):
    return value.isoformat(timespec="seconds")+"Z" if value else None


def _state(row):
    return dict(stateVersion=row.state_version,
        readAt=row.read_at.isoformat(timespec='microseconds') + 'Z' if row.read_at else None,
        archivedAt=row.archived_at.isoformat(timespec='microseconds') + 'Z' if row.archived_at else None)


def _validate_history(session):
    from nicegui_app.persistence.notification_state import validate_history
    try:
        validate_history(lambda statement: session.execute(text(statement)))
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise WorkflowConflictError('Personal notification state needs recovery review.') from error


def publication_notice_contexts(session, *, include_template_text=False, documents=None, schedules=(), notice_ids=()):
    from nicegui_app.persistence.publication_notices import validate_history
    try:
        return validate_history(lambda statement: session.execute(text(statement)), include_template_text=include_template_text,
                                documents=documents, schedules=schedules, notice_ids=notice_ids)
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise WorkflowConflictError('Publication notification evidence needs recovery review.') from error


def _within_reminder_window(day, service_start, reference, until):
    starts = datetime.combine(day, service_start, reference.tzinfo)
    return reference.astimezone(timezone.utc) < starts.astimezone(timezone.utc) <= until


def _reminder_schedules(session, actor, temporal):
    reference = temporal.reference
    lead = temporal.policy.duty_reminder_lead_minutes
    if not lead or reference is None:
        return set(), None
    until = reference.astimezone(timezone.utc) + timedelta(minutes=lead)
    occupancy = PublicationOccupancyRecord
    rows = session.execute(select(occupancy.schedule_id, occupancy.duty_date, occupancy.start_minute).where(
        occupancy.person_id == actor.person.id,
        occupancy.duty_date.between(reference.date(), until.astimezone(reference.tzinfo).date())))
    schedules = {identity for identity, day, minute in rows
                 if _within_reminder_window(day, time(*divmod(minute, 60)), reference, until)}
    return schedules, until


class MemberNotifications:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def unread_count(self):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor = resolve_actor(session, self.portal._guard(), require_team=False)
            _validate_history(session)
            return _unread_count(session, actor)

    @staticmethod
    def _rows(actor):
        member = select(MemberNotificationRecord.scope.label("scope"), MemberNotificationRecord.request_id.label("requestId"),
            MemberNotificationRecord.version.label("version"), MemberNotificationRecord.kind.label("kind"),
            func.coalesce(func.json_extract(MemberExchangeRecord.document, "$.kind"), "DIRECT").label("proposalKind"),
            MemberNotificationRecord.created_at.label("createdAt"), MemberNotificationRecord.read_at.label("readAt"),
            MemberNotificationRecord.archived_at.label('archivedAt'), MemberNotificationRecord.state_version.label('stateVersion'))
        member = member.join(MemberExchangeRecord, MemberExchangeRecord.id == MemberNotificationRecord.request_id).where(
            MemberNotificationRecord.account_id == actor.account.id)
        person = select(literal("person"), PersonNoticeRecord.event_id, literal(1), PersonNoticeRecord.kind,
            literal("PERSON_NOTICE"), PersonNoticeRecord.created_at, PersonNoticeRecord.read_at,
            PersonNoticeRecord.archived_at, PersonNoticeRecord.state_version).where(PersonNoticeRecord.person_id == actor.person.id)
        return union_all(member, person)

    def page(self, *, page=1, unread=False, view=None, with_current_duties=False, order="latest",
             show_duty_reminders=True):
        self.portal._guard()
        if type(page) is not int or not 1 <= page <= 2**31-1 or type(unread) is not bool:
            raise ValueError("Choose an inbox page and explicit unread filter.")
        if view is None:
            view = 'unread' if unread else 'all'
        elif type(view) is not str or view not in _VIEWS or unread:
            raise ValueError('Choose one explicit inbox view.')
        if order not in ('latest', 'deadline') or (order == 'deadline' and view != 'needs_action'):
            raise ValueError('Deadline order is available only for tasks that need action.')
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor = resolve_actor(session, self.portal._guard(), require_team=False)
            _validate_history(session)
            source = self._rows(actor).subquery()
            unread_total = _unread_count(session, actor)
            query = _visible(source, view)
            # Needs action includes archived records. Resolve current authority and
            # task state BEFORE pagination; a historical kind is not a task flag.
            from nicegui_app.services.member_notification_actions import current_actions
            if view == 'needs_action':
                rows = [dict(row) for row in session.execute(query).mappings()]
                candidates = _task_rows(current_actions(self.portal, session, actor, rows), order)
                total = len(candidates)
            elif view == 'unread':
                total = unread_total
            else:
                total = session.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
            pages = max(1, (total+19)//20)
            page = min(page, pages)
            if view == 'needs_action':
                rows = candidates[(page-1)*20:page*20]
            else:
                rows = current_actions(self.portal, session, actor,
                    [dict(row) for row in session.execute(query.offset((page-1)*20).limit(20)).mappings()])
            items = [{**dict(item), 'createdAt': timestamp(item['createdAt']), 'readAt': timestamp(item['readAt']),
                'archivedAt': timestamp(item['archivedAt'])} for item in rows]
            dated_items = {item['requestId']: item for item in items
                           if item['scope'] == 'person' and item['kind'] == 'dated_availability_changed'}
            if dated_items:
                changes = session.execute(select(PersonNoticeRecord.event_id, OperationCommandRecord.result_json)
                    .join(OperationCommandRecord, OperationCommandRecord.command_id == PersonNoticeRecord.command_id)
                    .where(PersonNoticeRecord.person_id == actor.person.id,
                           PersonNoticeRecord.event_id.in_(dated_items),
                           OperationCommandRecord.operation_type == 'head_dated_availability_batch'))
                for event_id, document in changes:
                    receipt = json.loads(document)
                    own = next(row for row in receipt['review']['people'] if row['personId'] == actor.person.id)
                    dated_items[event_id]['availabilityChange'] = {
                        'dates': [day['date'] for day in own['calendar']
                                  if day.get('activityChanged', day['before'] != day['after'])],
                        'allowed': receipt['allowed'], 'ruleProfile': receipt['scope']['ruleProfile']}
                    change = dated_items[event_id]['availabilityChange']
                    if any(duty['date'] in change['dates'] for duty in own['affected']):
                        change['publishedDutyAffected'] = True
                    if 'activity' in receipt['scope']:
                        change['activity'] = receipt['scope']['activity']
                    if receipt['allowed'] and any(day.get('restrictionCount') and day['date'] in change['dates']
                                                  for day in own['calendar']):
                        change['restrictionsRetained'] = True
            reminder_schedules, reminder_until = set(), None
            if show_duty_reminders:
                temporal = member_business_time(session)
                reminder_schedules, reminder_until = _reminder_schedules(session, actor, temporal)
            from roster_core.publication import PublicationRead
            notice_ids = {item['requestId'] for item in items if item['scope'] == 'person' and with_current_duties}
            documents = PublicationRead() if notice_ids or reminder_schedules else None
            contexts = publication_notice_contexts(session, include_template_text=True, documents=documents,
                                                   schedules=reminder_schedules, notice_ids=notice_ids)
            publication_items = [(item, contexts[item['requestId']]) for item in items
                                 if item['scope'] == 'person' and item['requestId'] in contexts]
            schedules = {reference['scheduleId'] for _, reference in publication_items}
            latest_events = {}
            if schedules:
                current = dict(session.execute(select(PublicationCurrentRecord.schedule_id, PublicationCurrentRecord.version)
                    .where(PublicationCurrentRecord.schedule_id.in_(schedules))).all())
                latest_events = {event['scheduleId']: event for event in contexts.values()
                                 if current.get(event['scheduleId']) == event['publicationVersion']}
            for item, reference in publication_items:
                latest = latest_events[reference['scheduleId']]
                item['publication'] = dict(scheduleId=reference['scheduleId'],
                    publicationVersion=reference['publicationVersion'], currentVersion=latest['publicationVersion'],
                    currentStatus='withdrawn' if latest['kind'] == 'roster_withdrawn' else 'published', href='/members')
                if 'message' in reference:
                    item['publication']['message'] = reference['message']
            result = {"page": page, "pages": pages, "total": total, "unreadTotal": unread_total, "items": items, 'view': view}
            if with_current_duties or reminder_schedules:
                from nicegui_app.services.member_home import project_publication_duties
                try:
                    scoped = (schedules if with_current_duties else set()) | reminder_schedules
                    duties = project_publication_duties(self.workflow, session, actor, scoped, contexts, documents=documents)
                except (ValueError, SQLAlchemyError):
                    # The notices were read successfully. Keep their history and
                    # offer a read retry; never turn an unverifiable index into empty duties.
                    if with_current_duties:
                        result['publicationDuties'] = None
                    if reminder_schedules:
                        result['dutyReminders'] = None
                else:
                    if with_current_duties:
                        result['publicationDuties'] = {identity: duties[identity] for identity in schedules}
                    if reminder_schedules:
                        result['dutyReminders'] = sorted(
                            (duty for identity in reminder_schedules for duty in duties[identity]['duties']
                             if _within_reminder_window(date.fromisoformat(duty['date']),
                                    time.fromisoformat(duty['serviceStart']), temporal.reference, reminder_until)),
                            key=lambda duty: (duty['date'], duty['serviceStart'], duty['scheduleId'], duty['seat']))
            return result

    def next_action(self, *, view, order, page, position, anchor, excluded):
        """Continue the same visible inbox sequence using its current authorized projection."""
        self.portal._guard()
        if (type(view) is not str or view not in _VIEWS
                or order not in ("latest", "deadline") or (order == "deadline" and view != "needs_action")
                or type(page) is not int or not 1 <= page <= 2**31 - 1
                or type(position) is not int or not 0 <= position < 20
                or type(anchor) is not str or re.fullmatch(r"[0-9a-f]{24}", anchor) is None):
            raise ValueError("Choose the original inbox view and row.")
        from nicegui_app.services.member_notification_actions import current_actions
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor = resolve_actor(session, self.portal._guard(), require_team=False)
            _validate_history(session)
            query = _visible(self._rows(actor).subquery(), view)
            rows = current_actions(self.portal, session, actor, session.execute(query).mappings())
            if view == "needs_action":
                rows = _task_rows(rows, order)
            # If the completed row has vanished, its former slot now contains
            # the next row. Follow the current order from that slot onwards.
            start = (page - 1) * 20 + position
            for index, item in enumerate(rows):
                if notification_anchor(item) == anchor:
                    start = index + 1
                    break
            seen = set()
            for index, item in enumerate(rows):
                href = item.get("actionHref")
                if (not item["needsAction"] or not href or href in seen
                        or item.get("needsActionReason") not in _ACTIONABLE_REASONS):
                    continue
                seen.add(href)
                if (index < start or item["requestId"] in excluded
                        or any(part in excluded for part in href.split("/"))):
                    continue
                return {"href": href, "page": index // 20 + 1, "position": index % 20,
                        "anchor": notification_anchor(item)}
            return None

    def mark_read(self, notifications, *, command_id):
        return self._change(notifications, action='read', command_id=command_id, legacy_allowed=True)

    def change(self, notifications, *, action, command_id):
        return self._change(notifications, action=action, command_id=command_id, legacy_allowed=False)

    def _change(self, notifications, *, action, command_id, legacy_allowed):
        self.portal._guard()
        command_id = normalize_command_id(command_id)
        if type(action) is not str or action not in {'read', 'unread', 'archive', 'restore'}:
            raise ValueError('Choose a supported personal inbox action.')
        keys = normalize_selection(notifications, require_versioned=not legacy_allowed)
        versioned = len(keys[0]) == 4
        operation = 'member_notifications_read' if action == 'read' else 'member_notifications_state_changed'
        payload = {'notifications': keys}
        if action != 'read':
            payload['action'] = action

        def owned_rows(session, actor):
            rows = session.scalars(select(MemberNotificationRecord).where(MemberNotificationRecord.account_id == actor.account.id,
                tuple_(MemberNotificationRecord.scope, MemberNotificationRecord.request_id, MemberNotificationRecord.version).in_(
                    [key[:3] for key in keys if key[0] != "person"]))).all()
            personal = session.scalars(select(PersonNoticeRecord).where(PersonNoticeRecord.person_id == actor.person.id,
                PersonNoticeRecord.event_id.in_([key[1] for key in keys if key[0] == "person"]))).all()
            if len(rows)+len(personal) != len(keys):
                raise PermissionError('Only exact notifications delivered to your account can be changed.')
            owned = {(row.scope, row.request_id, row.version): row for row in rows}
            owned.update({('person', row.event_id, 1): row for row in personal})
            return owned

        def authorize(session):
            # The same mailbox subject may legitimately move to another account.
            # Replay skips perform(), so ownership MUST be checked before claim.
            actor = resolve_actor(session, self.portal._guard(), require_team=False)
            _validate_history(session)
            owned_rows(session, actor)
            existing = session.get(OperationCommandRecord, command_id)
            if existing is not None and existing.status == 'committed':
                receipt = self.workflow._decode_operation_receipt(existing.result_json)
                frozen = receipt.get('actorEvidence', {})
                if (frozen.get('accountId') != actor.account.id or frozen.get('personId') != actor.person.id):
                    raise PermissionError('This notification command is unavailable to the current identity.')

        def perform(session):
            actor = resolve_actor(session, self.portal._guard(), require_team=False)
            owned = owned_rows(session, actor)
            # Check the COMPLETE selection, including desired no-ops, before any
            # change. Legacy recovery cannot overwrite a deliberate later unread.
            for key in keys:
                row = owned[key[:3]]
                if (versioned and row.state_version != key[3]
                        or not versioned and row.read_at is None and row.state_version != 0):
                    raise WorkflowConflictError('Notification state changed. Review the current inbox before a new command.')
            now, changed, result = self.workflow._now(), 0, []
            clock = now.isoformat(timespec='microseconds') + 'Z'
            for key in keys:
                row = owned[key[:3]]
                before = _state(row)
                after = transition(before, action, clock)
                changed += after != before
                owner_kind, owner_id = ('person', actor.person.id) if key[0] == 'person' else ('account', actor.account.id)
                sequence = session.scalar(select(func.max(NotificationStateHistoryRecord.sequence)).where(
                    NotificationStateHistoryRecord.owner_kind == owner_kind, NotificationStateHistoryRecord.owner_id == owner_id,
                    NotificationStateHistoryRecord.scope == key[0], NotificationStateHistoryRecord.request_id == key[1],
                    NotificationStateHistoryRecord.version == key[2])) or 0
                document = dict(schema='service-weave.notification-state/1', ownerKind=owner_kind, ownerId=owner_id,
                    scope=key[0], requestId=key[1], version=key[2], sequence=sequence+1, commandId=command_id,
                    operation=operation, action=action, format='versioned' if versioned else 'legacy', before=before, after=after)
                session.add(NotificationStateHistoryRecord(owner_kind=owner_kind, owner_id=owner_id, scope=key[0],
                    request_id=key[1], version=key[2], sequence=sequence+1, command_id=command_id,
                    document=json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(',', ':')), created_at=now))
                row.state_version = after['stateVersion']
                row.read_at = datetime.fromisoformat(after['readAt'][:-1]) if after['readAt'] else None
                row.archived_at = datetime.fromisoformat(after['archivedAt'][:-1]) if after['archivedAt'] else None
                item = dict(scope=key[0], requestId=key[1], version=key[2])
                item.update(public_state(after) if versioned else {'readAt': timestamp(row.read_at)})
                result.append(item)
            if not versioned:
                return dict(markedRead=changed, notifications=result)
            receipt = dict(operation=operation, action=action, changed=changed, notifications=result)
            if action == 'read':
                receipt['markedRead'] = changed
            return receipt
        return self.portal._observed_command(operation, command_id, payload, perform, account_only=True,
            authorize_before_claim=authorize)
