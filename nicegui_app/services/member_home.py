"""Atomic, identity-bound member projection; never a privileged publication API.

Local publication series belong to Study Prefects. Phase B external teams are
separate projections and cannot become this team's shared roster. The lightweight
read selects metadata only, without decoding documents or calculating schedules.
"""
from hashlib import sha256
from calendar import monthrange
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import re

from sqlalchemy import func, or_, select, true

from nicegui_app.persistence.models import (
    AvailabilityReductionRecord, AvailabilityChangeRecord, DatedDraftRevisionRecord, ExchangeReservationRecord,
    MemberExchangeRecord, PublicationCurrentRecord, PublicationOccupancyRecord,
    PublicationRevisionRecord, PublicationSeriesRecord, TeamMembershipRecord, PersonRecord,
    AuditEventRecord, OperationCommandRecord,
)
from nicegui_app.persistence.member_exchanges import ACTIVE
from nicegui_app.services.member_authorization import member_business_time, resolve_actor
from nicegui_app.services.member_exchange_timing import recipient_stop_time
from nicegui_app.services.member_notifications import MemberNotifications
from nicegui_app.services.nonservice_corrections import OPERATION as CORRECTION, current_exclusions
from nicegui_app.services.phase_b import coordination_revision, own_duty_status
from nicegui_app.services.roster_presentation import draft_post_title, roster_location_label
from nicegui_app.services.workflow_types import WorkflowConflictError
from roster_core.exchange_time import window
from roster_core.publication import PublicationId, effective_occupancy
from roster_core.schedule_draft import draft_kind
from roster_policy.configurable import BusinessId, ScheduleMode


def _token(value):
    return sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def _metadata(session):
    current, revision, series = PublicationCurrentRecord, PublicationRevisionRecord, PublicationSeriesRecord
    # The transaction's audit sequence is durable across equal wall-clock times,
    # backups and clock changes. Notification/recovery audits must not reorder it.
    committed = select(func.min(AuditEventRecord.id)).where(
        AuditEventRecord.command_id == revision.command_id,
        AuditEventRecord.event_type == OperationCommandRecord.operation_type,
    ).correlate(revision, OperationCommandRecord).scalar_subquery()
    rows = session.execute(select(series.schedule_id, current.version, revision.created_at,
        DatedDraftRevisionRecord.mode, func.json_extract(revision.document, "$.status"), committed.label('sequence'),
        revision.command_id)
        .select_from(series).outerjoin(current, current.schedule_id == series.schedule_id)
        .outerjoin(revision, (revision.schedule_id == current.schedule_id) & (revision.version == current.version))
        .outerjoin(DatedDraftRevisionRecord, (DatedDraftRevisionRecord.schedule_id == revision.source_draft_id)
            & (DatedDraftRevisionRecord.version == revision.source_draft_version))
        .outerjoin(OperationCommandRecord, OperationCommandRecord.command_id == revision.command_id)
        .order_by(series.schedule_id)).all()
    # Coordinated corrections commit child publications in their parent's transaction.
    # Their durable receipt names each child; the parent owns the main audit event.
    missing = {row[6] for row in rows if row[5] is None and row[6] is not None}
    parents = {}
    if missing:
        child = func.json_each(OperationCommandRecord.result_json, '$.publications').table_valued('value')
        child_id = func.json_extract(child.c.value, '$.commandId')
        parents = dict(session.execute(select(child_id, func.min(AuditEventRecord.id))
            .select_from(OperationCommandRecord).join(child, true()).join(AuditEventRecord,
                (AuditEventRecord.command_id == OperationCommandRecord.command_id)
                & (AuditEventRecord.event_type == OperationCommandRecord.operation_type))
            .where(OperationCommandRecord.status == 'committed', child_id.in_(missing))
            .group_by(child_id)).all())
    rows = [tuple(row[:5]) + (row[5] if row[5] is not None else parents.get(row[6]),) for row in rows]
    latest = dict(session.execute(select(revision.schedule_id, func.max(revision.version)).group_by(revision.schedule_id)).all())
    if any(version is None or created is None or mode is None or sequence is None or status not in {"published", "withdrawn"}
           or latest.get(identity) != version for identity, version, created, mode, status, sequence in rows):
        raise WorkflowConflictError("The current publication pointer needs recovery review.")
    return rows


def _roster_revision(actor, metadata, coordination, temporal):
    # A month is complete but the home list is capped. Compare their source,
    # never their row counts or the two view-specific read versions.
    return _token({"actor": actor.evidence(), "publications": [tuple(r) for r in metadata],
                   "coordination": coordination, "policy": temporal.policy_revision,
                   "schoolDate": temporal.membership_date})


def _latest_weekly(metadata):
    eligible = (m for m in metadata if m[3:5] == ("weekly", "published"))
    return max(eligible, key=lambda m: (m[5], m[0]), default=None)


def _occupancy_key(row):
    return (row.schedule_id, row.version, row.person_id, row.duty_date, row.business,
            row.seat_index, row.team_id, row.start_minute, row.end_minute, row.mode)


def _duty_distribution(session, actor, memberships, assignments, today, *, has_corrections):
    """Count effective weekly seats for this school year. Only the histogram and own count leave the service."""
    year = actor.membership.year_start
    monday = today - timedelta(days=today.weekday())
    start = max(date(year, 9, 1), monday - timedelta(weeks=3))
    stop = min(date(year + 1, 9, 1), monday + timedelta(weeks=1))
    totals = {m.person_id: 0 for m in memberships
              if m.active and m.year_start == year and m.starts_on <= today < m.ends_before}
    weekly = [r for r in assignments if r.mode is ScheduleMode.WEEKLY and start <= r.duty_date < stop]
    if not weekly:
        return None
    excluded = current_exclusions(session) if has_corrections else ()
    for r in weekly:
        if r.person_id in totals and (r.schedule_id.value, r.person_id, r.seat.value) not in excluded:
            totals[r.person_id] += 1
    return {"start": start.isoformat(), "end": (stop - timedelta(days=1)).isoformat(),
            "mine": totals[actor.person.id], "total": len(totals),
            "groups": [{"count": n, "people": people} for n, people in sorted(Counter(totals.values()).items())]}


def _next_reply(exchanges, account_id, now, reference):
    # Use the full inbox, even when a request has fallen out of the recent activity list.
    waiting, rechecking = [], []
    for row in exchanges:
        if row.status != "WAITING_RECIPIENT" or row.applicant_id == account_id:
            continue
        stop = datetime.fromisoformat(row.reply_stop.removesuffix("Z")) if row.reply_stop else None
        due = min((d for d in (row.reply_deadline, row.final_deadline, stop) if d is not None), default=None)
        if due is None or now < due:
            queue = rechecking if row.needs_recheck else waiting
            queue.append((due, row))
    # Keep the original link and deadline while checking. Do not show a stale proposal.
    queue = waiting or rechecking
    if not queue:
        return None, None
    due, first = min(queue, key=lambda item: (item[0] is None, item[0], item[1].created_at))
    deadline = due.replace(tzinfo=timezone.utc).astimezone(reference.tzinfo).isoformat() if due else None
    if first.needs_recheck:
        return None, {"href": "/members/exchanges/" + first.id, "due": deadline}
    return {"id": first.id, "count": len(waiting), "due": deadline}, None


def _swap_comparison(publication, recipient, sides):
    """Show only the recipient's two duties while both original seats still match."""
    from nicegui_app.persistence.member_exchanges import assignment, receiving_scopes, same_assignment
    from nicegui_app.services.dated_document import service_display_fields
    from nicegui_app.services.member_exchange_validation import seat, seat_value

    if publication is None:
        return None
    before, after = json.loads(sides)
    try:
        parties, _ = receiving_scopes({"before": before, "after": after})
        if parties[1] != recipient:
            return None
        keys = [seat(seat_value(item)) for item in before]
        if not all(same_assignment(assignment(publication, key), item) for key, item in zip(keys, before)):
            return None
    except (ValueError, KeyError, TypeError):
        # The full request remains available for review. Do not present stale arrangements.
        return None
    fields = ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")
    return {side: {**{name: duty[name] for name in fields}, **service_display_fields(publication.plan, key)}
            for side, duty, key in (("current", before[1], keys[1]), ("proposed", after[0], keys[0]))}


def read_home(portal, *, revision_only=False, documents=None):
    portal._guard()
    workflow = portal._workflow
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        temporal_context = member_business_time(session)
        policy = temporal_context.policy
        now, reference = temporal_context.utc_now, temporal_context.reference
        actor = resolve_actor(session, portal._guard(), require_team=False)
        active = bool(actor.membership and actor.membership.active and actor.membership.team_id == "study_prefects")
        metadata = _metadata(session)
        # Tokens contain versions/keys, not private request bodies or contact data.
        occupied = session.scalars(select(PublicationOccupancyRecord).where(
            PublicationOccupancyRecord.person_id == actor.person.id)).all()
        exchanges = session.execute(select(MemberExchangeRecord.id, MemberExchangeRecord.version,
            MemberExchangeRecord.status, MemberExchangeRecord.needs_recheck, MemberExchangeRecord.created_at,
            MemberExchangeRecord.applicant_id, MemberExchangeRecord.reply_deadline, MemberExchangeRecord.final_deadline,
            recipient_stop_time(actor.account.id).label("reply_stop"))
            .where(or_(MemberExchangeRecord.applicant_id == actor.account.id,
                MemberExchangeRecord.recipient_id == actor.account.id))
            .order_by(MemberExchangeRecord.created_at.desc(), MemberExchangeRecord.id)).all()
        availability = session.execute(select(AvailabilityReductionRecord.id, AvailabilityReductionRecord.version,
            AvailabilityReductionRecord.status, AvailabilityReductionRecord.created_at)
            .where(AvailabilityReductionRecord.prefect_id == actor.person.id)
            .order_by(AvailabilityReductionRecord.created_at.desc(), AvailabilityReductionRecord.id)).all()
        notices = MemberNotifications._rows(actor).subquery()
        unread = session.scalar(select(func.count()).select_from(notices).where(
            notices.c.readAt.is_(None), notices.c.archivedAt.is_(None)))
        from nicegui_app.persistence.models import NotificationStateHistoryRecord
        notification_revision = session.scalar(select(func.max(NotificationStateHistoryRecord.id)).where(or_(
            (NotificationStateHistoryRecord.owner_kind == 'account') & (NotificationStateHistoryRecord.owner_id == actor.account.id),
            (NotificationStateHistoryRecord.owner_kind == 'person') & (NotificationStateHistoryRecord.owner_id == actor.person.id))))
        coordination = coordination_revision(session, now)
        # Small revision vectors, not the broad generation-input fingerprint.
        membership_versions = session.execute(select(TeamMembershipRecord.membership_id,
            TeamMembershipRecord.membership_version, PersonRecord.version, TeamMembershipRecord.person_id,
            TeamMembershipRecord.year_start, TeamMembershipRecord.active,
            TeamMembershipRecord.starts_on, TeamMembershipRecord.ends_before).join(PersonRecord,
                PersonRecord.id == TeamMembershipRecord.person_id)
            .where(TeamMembershipRecord.team_id == "study_prefects")
            .order_by(TeamMembershipRecord.membership_id)).all()
        availability_sequence = session.scalar(select(func.max(AvailabilityChangeRecord.sequence)).where(
            AvailabilityChangeRecord.team_id == "study_prefects"))
        show_team = active and reference is not None
        reply, checking = _next_reply(exchanges, actor.account.id, now, reference) if show_team else (None, None)
        corrections = session.scalar(select(func.count()).select_from(OperationCommandRecord).where(
            OperationCommandRecord.operation_type == CORRECTION, OperationCommandRecord.status == "committed")) if show_team else None
        temporal = []
        if reference:
            for r in occupied:
                assignment = {"date": r.duty_date.isoformat(), "serviceStart": f"{r.start_minute//60:02}:{r.start_minute%60:02}"}
                temporal.append((r.schedule_id, r.duty_date, r.business, r.seat_index,
                    r.duty_date < reference.date() or r.duty_date == reference.date() and r.end_minute <= reference.hour*60+reference.minute,
                    window([assignment], policy, now)["closed"] if not policy.missing_for("exchange") else None))
        roster_revision = _roster_revision(actor, metadata, coordination, temporal_context)
        version = _token({"rosterRevision": roster_revision, "active": active,
            "personVersion": actor.person.version,
            "own": sorted((_occupancy_key(r) for r in occupied)), "exchanges": [tuple(r) for r in exchanges],
            "availability": [tuple(r) for r in availability], "unread": unread, 'notificationRevision': notification_revision,
            "temporal": temporal,
            "corrections": corrections, "reply": reply, "checking": checking,
            "membershipVersions": [tuple(r) for r in membership_versions], "availabilitySequence": availability_sequence})
        blockers = []
        if not reference:
            blockers.append({"code": "SCHOOL_TIMEZONE_REQUIRED", "actor": "head", "action": "configure_policy"})
        if not active:
            blockers.append({"code": "MEMBERSHIP_INACTIVE", "actor": "head", "action": "review_departure"})
        if policy.missing_for("exchange"):
            blockers.append({"code": "EXCHANGE_POLICY_REQUIRED", "actor": "head", "action": "configure_policy"})
        base = {"contractVersion": "member-home/1", "readVersion": version, "rosterRevision": roster_revision,
            "referenceTime": reference.isoformat() if reference else None, "blockers": blockers}
        if revision_only:
            return base
        # Reuse the canonical reader: source, command, transition and exception
        # proofs are checked in this same transaction, not exposed to the browser.
        publications = workflow._read_publication_rows(session, documents=documents)
        assignments = effective_occupancy(publications)
        expected = {_occupancy_key_from_fact(r) for r in assignments if r.person_id == actor.person.id}
        if expected != {_occupancy_key(r) for r in occupied}:
            raise WorkflowConflictError("The effective duty index needs recovery review.")
        by_id = {p.identity.value: p for p in publications}
        if reply:
            # Only open the recipient's next proposal. Never load request reasons or contacts.
            request_id = reply.pop("id")
            reply["href"] = "/members/exchanges/" + request_id
            doc = MemberExchangeRecord.document
            schedule, kind, sender, day, sides = session.execute(select(MemberExchangeRecord.schedule_id,
                func.json_extract(doc, "$.kind"), func.json_extract(doc, "$.before[0].name"),
                func.json_extract(doc, "$.before[0].date"), func.json_extract(doc, "$.before", "$.after"))
                .where(MemberExchangeRecord.id == request_id, MemberExchangeRecord.recipient_id == actor.account.id)).one()
            if kind in (None, "DIRECT"):
                reply.update(action="swap", sender=sender, date=day)
                comparison = _swap_comparison(by_id.get(schedule), actor.person.id, sides)
                if comparison:
                    reply["comparison"] = comparison
            elif kind in ("ONE_WAY_COVER", "RECIPROCAL_COVER"):
                reply.update(action="cover", sender=sender, date=day)
            elif kind in ("DRAFT_RECIPROCAL_RETURN", "RECIPROCAL_RETURN", "RECIPROCAL_RECONFIRM", "RECIPROCAL_WAIVER"):
                reply.update(action="return")
        duties = _duties_with_actions(session, actor, temporal_context, publications, occupied)
        duties.sort(key=lambda d: (d["date"], d["serviceStart"], d["seat"], d["scheduleId"]))
        upcoming = []
        if reference:
            cutoff = reference.isoformat()[:16]
            past = []
            for duty in duties:
                if duty["date"] + "T" + duty["serviceEnd"] > cutoff:
                    upcoming.append(duty)
                else:
                    past.append(duty)
            duties = upcoming + past[::-1]
        duties = duties[:50]
        own_duty_status(session, actor.person.id, duties, now=now, publications=publications)
        selected = _latest_weekly(metadata) if active else None
        projection = _roster(by_id[selected[0]], selected[2]) if selected else None
        requests = ([{"type": "exchange", "id": r.id, "version": r.version, "status": r.status,
            "needsRecheck": r.needs_recheck, "role": "applicant" if r.applicant_id == actor.account.id else "recipient",
            "href": "/members/exchanges/" + r.id} for r in exchanges[:20]] +
            [{"type": "availability", "id": r.id, "version": r.version, "status": r.status,
                "href": "/members/availability"} for r in availability[:20]])
        # A first, future term is different from leaving the team. The rows are
        # already part of this read's revision, so the date also refreshes in place.
        if not active and not duties and not requests:
            first = min((m for m in membership_versions if m.person_id == actor.person.id),
                        key=lambda m: m.starts_on, default=None)
            if first and first.active and first.starts_on > temporal_context.membership_date:
                base['joiningOn'] = first.starts_on.isoformat()
        return {**base, "name": actor.person.name_zh, "membershipActive": active,
            "head": actor.global_grant is not None,
            "nextDuty": upcoming[0] if upcoming else None, "ownDuties": duties, "ownDutiesLimit": 50,
            "latestPublishedRoster": projection, "requests": requests, "unreadCount": unread,
            "nextReply": reply, "checkingReply": checking,
            "dutyDistribution": _duty_distribution(session, actor, membership_versions, assignments,
                reference.date(), has_corrections=bool(corrections)) if show_team else None,
            "availableActions": ["security", "notifications"] + (["availability", "requests"] if active else [])}



def read_month(portal, month):
    """All of the authenticated person's effective seats in one calendar month.

    The caller supplies no person ID. Current publication proofs and the scoped
    occupancy index are checked in one read transaction, including empty months.
    """
    portal._guard()
    if type(month) is not str or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("Choose a calendar month in YYYY-MM format.")
    year, number = map(int, month.split("-"))
    first = date(year, number, 1)
    last = first.replace(day=monthrange(year, number)[1])
    workflow = portal._workflow
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        temporal = member_business_time(session)
        actor = resolve_actor(session, portal._guard(), require_team=False)
        metadata = _metadata(session)
        occupied = session.scalars(select(PublicationOccupancyRecord).where(
            PublicationOccupancyRecord.person_id == actor.person.id,
            PublicationOccupancyRecord.duty_date >= first,
            PublicationOccupancyRecord.duty_date <= last)).all()
        publications = workflow._current_publications(session)
        expected = {_occupancy_key_from_fact(r) for r in effective_occupancy(publications)
                    if r.person_id == actor.person.id and first <= r.duty_date <= last}
        if expected != {_occupancy_key(r) for r in occupied}:
            raise WorkflowConflictError("The effective duty index needs recovery review.")
        duties = _duties_with_actions(session, actor, temporal, publications, occupied)
        duties.sort(key=lambda d: (d["date"], d["serviceStart"], d["seat"], d["scheduleId"]))
        own_duty_status(session, actor.person.id, duties, now=temporal.utc_now, publications=publications)
        roster_revision = _roster_revision(actor, metadata, coordination_revision(session, temporal.utc_now), temporal)
        return {"contractVersion": "member-duty-month/1", "month": month,
                "referenceTime": temporal.reference.isoformat() if temporal.reference else None,
                "rosterRevision": roster_revision,
                "readVersion": _token({"rosterRevision": roster_revision, "month": month,
                    "own": sorted(_occupancy_key(row) for row in occupied),
                    "actions": [(d["canSwap"], d["reservation"]) for d in duties]}),
                "duties": duties}

def read_duty_concern(portal, identity, seat, version):
    """Resolve the selected revision against the signed-in person's effective seat."""
    principal = portal._guard()
    if (not isinstance(identity, str) or not re.fullmatch(r"ROSTER-[0-9a-f]{32}", identity)
            or not isinstance(seat, str) or len(seat) > 128 or type(version) is not int or version < 1):
        return {"status": "changed"}
    workflow = portal._workflow
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        actor = resolve_actor(session, principal, require_team=False)
        if not actor.membership or not actor.membership.active:
            # A former member can still read their own history, but cannot use this action.
            return {"status": "inactiveMembership"}
        occupied = session.scalars(select(PublicationOccupancyRecord).where(
            PublicationOccupancyRecord.person_id == actor.person.id,
            PublicationOccupancyRecord.schedule_id == identity,
            PublicationOccupancyRecord.version == version)).all()
        if not occupied:
            return {"status": "changed"}
        publication = workflow._read_publication(session, PublicationId(identity))
        expected = {_occupancy_key_from_fact(row) for row in effective_occupancy([publication])
                    if row.person_id == actor.person.id}
        if expected != {_occupancy_key(row) for row in occupied}:
            raise WorkflowConflictError("The effective duty index needs recovery review.")
        duties = _duties_with_actions(session, actor, member_business_time(session), [publication], occupied)
        duty = next((item for item in duties if item["seat"] == seat), None)
        if duty is None:
            return {"status": "changed"}
        from nicegui_app.services.member_profile_settings import head_contact_in_session
        contact = head_contact_in_session(session)['head']
        return {"status": "ok", "duty": duty, "email": contact['email'] if contact else None}


def project_publication_duties(workflow, session, actor, schedules, contexts, *, documents=None, include_roster=False, landing=False):
    """Inbox reads require a personal notice. A link can also open the team's home roster."""
    result = {identity: dict(scheduleId=identity, status="unavailable", version=None, dates=[], duties=[])
              for identity in schedules}
    visible = {event['scheduleId'] for event in contexts.values()
               if event['scheduleId'] in schedules and actor.person.id in event['recipients']}
    if (landing and not visible and actor.membership and actor.membership.active
            and actor.membership.team_id == "study_prefects"):
        current = _latest_weekly(_metadata(session))
        if current and current[0] in schedules:
            visible.add(current[0])
    if not visible:
        return result
    identities = tuple(PublicationId(identity) for identity in sorted(visible))
    if len(identities) == 1:
        publications = (workflow._read_publication(session, identities[0], documents=documents),)
    else:
        publications = workflow._read_publication_rows(session, identities=identities, documents=documents)
        if tuple(pub.identity for pub in publications) != identities:
            raise WorkflowConflictError("A requested publication is missing from the current roster history.")
    occupied = session.scalars(select(PublicationOccupancyRecord).where(
        PublicationOccupancyRecord.person_id == actor.person.id,
        PublicationOccupancyRecord.schedule_id.in_(visible))).all()
    expected = {_occupancy_key_from_fact(row) for row in effective_occupancy(publications)
                if row.person_id == actor.person.id}
    if expected != {_occupancy_key(row) for row in occupied}:
        raise WorkflowConflictError("The effective duty index needs recovery review.")
    for pub in publications:
        result[pub.identity.value].update(version=pub.version, dates=[d.isoformat() for d in pub.plan.schedule.dates],
                                          status="withdrawn" if pub.status == "withdrawn" else "empty")
        if (include_roster and pub.status == 'published' and draft_kind(pub.plan) == 'weekly'
                and actor.membership and actor.membership.active and actor.membership.team_id == 'study_prefects'):
            stored = session.get(PublicationRevisionRecord, (pub.identity.value, pub.version))
            result[pub.identity.value]['roster'] = _roster(pub, stored.created_at)
    temporal = member_business_time(session)
    duties = _duties_with_actions(session, actor, temporal, publications, occupied)
    own_duty_status(session, actor.person.id, duties, now=temporal.utc_now, publications=publications)
    duties.sort(key=lambda d: (d['date'], d['serviceStart'], d['seat']))
    for duty in duties:
        entry = result[duty['scheduleId']]
        entry['duties'].append(duty)
        entry['status'] = 'assigned'
    return result


def _duties_with_actions(session, actor, temporal, publications, occupied):
    if not occupied:
        return []
    active = bool(actor.membership and actor.membership.active and actor.membership.team_id == "study_prefects")
    claims = {(r.schedule_id, r.duty_date, r.business, r.seat_index): {"requestId": request.id,
        "status": request.status, "needsRecheck": request.needs_recheck}
        for r, request in session.execute(select(ExchangeReservationRecord, MemberExchangeRecord).join(
            MemberExchangeRecord, MemberExchangeRecord.id == ExchangeReservationRecord.request_id).where(
            MemberExchangeRecord.status.in_(ACTIVE), or_(MemberExchangeRecord.applicant_id == actor.account.id,
                MemberExchangeRecord.recipient_id == actor.account.id)))}
    return _duties(publications, occupied, claims=claims, active=active, policy=temporal.policy, now=temporal.utc_now)


def _duties(publications, occupied, *, claims=None, active=False, policy=None, now=None):
    """Own-seat projection shared by home and the complete month read."""
    from roster_policy.configurable import row_for_seat
    from nicegui_app.services.dated_document import service_display_fields
    by_id = {p.identity.value: p for p in publications}
    claims = claims or {}
    duties = []
    for record in occupied:
        publication = by_id[record.schedule_id]
        cell = next(c for c in publication.plan.cells if (c.key.duty_date, c.key.business.value, c.key.seat_index)
            == (record.duty_date, record.business, record.seat_index))
        row = row_for_seat(publication.plan.schedule, cell.key)
        duty = {"scheduleId": record.schedule_id, "version": record.version, "seat": cell.key.value,
            "date": record.duty_date.isoformat(), "post": record.business, "seatIndex": record.seat_index,
            "room": row.room, "serviceStart": row.service.start, "serviceEnd": row.service.end,
            **service_display_fields(publication.plan, cell.key),
            "mode": draft_kind(publication.plan),
            "occupancyException": any(g.anchor.seat == cell.key for g in publication.plan.occupancy_exceptions),
            "assignmentException": any(g.anchor.seat == cell.key for g in publication.plan.assignment_exceptions),
            "reservation": claims.get((record.schedule_id, record.duty_date, record.business, record.seat_index)),
            "canSwap": False}
        if duty["mode"] == "weekly" and row.business == BusinessId.ASSIST_IN_CHARGE:
            duty["postLabel"] = draft_post_title(row, weekly=True)
        if active and duty["mode"] == "weekly" and not duty["reservation"] and not policy.missing_for("exchange"):
            duty["canSwap"] = not window([duty], policy, now)["closed"]
        duties.append(duty)
    return duties


def _occupancy_key_from_fact(row):
    return (row.schedule_id.value, row.version, row.person_id, row.duty_date, row.seat.business.value,
            row.seat.seat_index, row.team_id, row.start_minute, row.end_minute, row.mode.value)


def _roster(publication, created):
    from nicegui_app.services.dated_document import ordered_roster_rows
    plan = publication.plan
    people = {p.id: p for p in plan.people}
    assigned = {c.prefect_id for c in plan.cells if c.prefect_id}
    counts = Counter(people[person].name for person in assigned)

    def display_name(person):
        if counts[person.name] > 1 and person.class_name:
            return f"{person.name} ({person.class_name})"
        return person.name

    result = {"scheduleId": publication.identity.value, "version": publication.version, "status": publication.status,
        "publishedAt": created.isoformat() + "Z", "dates": [d.isoformat() for d in plan.schedule.dates],
        "rows": [{"post": r.business.value, "seatIndex": r.seat_index, "room": r.room,
            "displayLabel": roster_location_label(r.business, r.business_name, r.room, custom_display=r.custom_display, weekly=True),
            **({"postLabel": draft_post_title(r, weekly=True)}
               if r.custom_display or r.business == BusinessId.ASSIST_IN_CHARGE else {}),
            "serviceStart": r.service.start, "serviceEnd": r.service.end} for r in ordered_roster_rows(plan)],
        "cells": [{"date": c.key.duty_date.isoformat(), "post": c.key.business.value,
            "seatIndex": c.key.seat_index, "state": c.state,
            "name": display_name(people[c.prefect_id]) if c.prefect_id else None,
            "className": people[c.prefect_id].class_name if c.prefect_id else None,
            "exception": any(g.anchor.seat == c.key for g in (*plan.assignment_exceptions, *plan.occupancy_exceptions))}
            for c in plan.cells]}
    if getattr(plan, 'effective_policies', ()):
        from nicegui_app.services.dated_document import dated_document
        from nicegui_app.services.roster_excel_reference import location_label
        matrix = dated_document(publication).presentation
        cells = {(cell['date'], cell['post'], cell['seatIndex']): cell for cell in result['cells']}
        rows = {(row['post'], row['seatIndex']): row for row in result['rows']}
        for row in matrix.rows:
            target_row = rows[row.spec.post.value, row.spec.slot_index]
            for cell in row.cells:
                key = cell.duty_date.isoformat(), cell.post.value, cell.slot_index
                if key not in cells:
                    result['cells'].append({'date': key[0], 'post': key[1], 'seatIndex': key[2],
                        'state': 'not_applicable', 'name': None, 'className': None, 'exception': False})
                elif cell.context is not None:
                    spec = cell.context
                    context = {'displayLabel': location_label(spec, weekly=True), 'room': spec.room,
                        'serviceStart': spec.service_time[0], 'serviceEnd': spec.service_time[1],
                        **({'postLabel': spec.business_name} if spec.custom_display else {})}
                    cells[key]['context'] = context
                    if any(context[field] != target_row[field] for field in ('displayLabel', 'serviceStart', 'serviceEnd')):
                        target_row['variableContext'] = True
    return result
