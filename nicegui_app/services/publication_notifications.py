"""Same-transaction publication notices using the existing Member authority clock."""
import hashlib
from roster_core.publication_notice import notice_change
from roster_core.schedule_draft import draft_kind
from nicegui_app.persistence.publication_notices import SCHEMA, STUDY_ADMIN_SCHEMA, encoded, publication_recipients


def record_event(session, previous, value):
    """Append one event and exact person notices; callers own command/backup/commit."""
    from sqlalchemy import select
    from nicegui_app.persistence.models import PersonNoticeRecord, PublicationNoticeEventRecord, PublicationRevisionRecord, TeamMembershipRecord
    from nicegui_app.services.directory_identity import membership_on
    from nicegui_app.services.member_authorization import member_business_time

    temporal = member_business_time(session)
    day = temporal.membership_date
    candidates = set(session.scalars(select(TeamMembershipRecord.person_id).where(
        TeamMembershipRecord.team_id == 'study_prefects', TeamMembershipRecord.starts_on <= day,
        TeamMembershipRecord.ends_before > day)))
    memberships = []
    for person in sorted(candidates):
        membership = membership_on(session, person, on=day, team_id='study_prefects')
        if membership is None or not membership.active:
            continue
        memberships.append(dict(membershipId=membership.membership_id, personId=person,
            teamId=membership.team_id, yearStart=membership.year_start,
            membershipVersion=membership.membership_version, startsOn=membership.starts_on.isoformat(),
            endsBefore=membership.ends_before.isoformat(), role=membership.role_code, active=True))
    kind, affected = notice_change(previous, value)
    scope_year = session.info.get("study_work_admin_year")
    if scope_year is not None and scope_year != value.plan.policy_ref.year_start:
        raise PermissionError("The publication belongs to another school year.")
    schema = SCHEMA if scope_year is None else STUDY_ADMIN_SCHEMA
    payload = dict(schema=schema, scheduleId=value.identity.value, publicationVersion=value.version,
        commandId=value.command_id, kind=kind, mode=draft_kind(value.plan),
        authority=dict(membershipDate=day.isoformat(), utcTime=temporal.utc_now.isoformat(timespec='microseconds') + 'Z',
                       policyRevision=temporal.policy_revision),
        eligibleMemberships=memberships, affectedPeople=list(affected),
        recipients=publication_recipients(schema, kind, draft_kind(value.plan), memberships, affected, scope_year,
                                          policy=temporal.policy))
    document = encoded(payload)
    identity = hashlib.sha256(document.encode('utf-8')).hexdigest()
    revision = session.get(PublicationRevisionRecord, (value.identity.value, value.version))
    if revision is None or revision.command_id != value.command_id:
        raise ValueError('A publication notice requires its exact stored publication revision.')
    session.add(PublicationNoticeEventRecord(command_id=value.command_id, event_id=identity,
        schedule_id=value.identity.value, version=value.version, document=document, created_at=revision.created_at))
    for person in payload['recipients']:
        session.add(PersonNoticeRecord(event_id=identity, person_id=person, kind=kind,
            command_id=value.command_id, created_at=revision.created_at))
    if kind != "roster_unchanged":
        record_external_overlap_notices(session, previous, value, day, revision.created_at, payload["recipients"])


def record_external_overlap_notices(session, previous, value, day, created_at, already_notified):
    """Supplement a roster notice for exact overlap additions and removals."""
    from sqlalchemy import select
    from roster_core.occupancy_exception import fact_for
    from nicegui_app.persistence.models import MemberAccountRecord, PersonMergeRecord, PersonNoticeRecord, TeamMembershipRecord
    from nicegui_app.services.member_authorization import has_verified_login
    from nicegui_app.services.member_security import digest

    before = tuple(grant for grant in previous.plan.assignment_exceptions if grant.external) if previous else ()
    after = tuple(grant for grant in value.plan.assignment_exceptions if grant.external)
    if not before and not after:
        return

    old = {fact_for(previous.plan, previous.identity.value, cell) for cell in previous.plan.cells
           if cell.state == "assigned"} if previous and previous.status == "published" else set()
    current = {fact_for(value.plan, value.identity.value, cell) for cell in value.plan.cells
               if cell.state == "assigned"} if value.status == "published" else set()
    added = {item for grant in after if grant.anchor in current - old for item in grant.external.hard}
    removed = {item for grant in before if grant.anchor in old - current for item in grant.external.hard}
    if removed:
        removed = _still_current_intervals(session, previous, removed)
    overlaps = added | removed
    if not overlaps:
        return
    teams = {"study_prefects", *(item.team_id for item in overlaps)}
    people = {item.person_id for item in overlaps}
    people.update(session.scalars(select(TeamMembershipRecord.person_id).where(
        TeamMembershipRecord.team_id.in_(teams), TeamMembershipRecord.active.is_(True),
        TeamMembershipRecord.role_code == "head", TeamMembershipRecord.starts_on <= day,
        TeamMembershipRecord.ends_before > day)))
    account = MemberAccountRecord
    merged = select(PersonMergeRecord.source_id).where(PersonMergeRecord.active.is_(True))
    recipients = set(session.scalars(select(account.prefect_id).where(
        account.prefect_id.in_(people - set(already_notified)), account.status == "active",
        account.account_kind != "teacher_reader", has_verified_login(), ~account.prefect_id.in_(merged))))
    kind = "cross_team_overlap_exception"
    event = digest([value.command_id, kind])
    for person in sorted(recipients):
        session.add(PersonNoticeRecord(event_id=event, person_id=person, kind=kind,
            command_id=value.command_id, created_at=created_at))


def _still_current_intervals(session, previous, removed):
    """Use a fresh projection for old proofs, including when withdrawing a roster."""
    from dataclasses import replace
    from logging import getLogger
    from nicegui_app.services.phase_b import project_people
    from nicegui_app.services.workflow_types import WorkflowConflictError

    owners = {item.person_id for item in removed}
    people = [replace(person, external_duties=None) for person in previous.plan.people if person.id in owners]
    try:
        projected = project_people(session, people, {item.duty_date for item in removed})
    except (ValueError, WorkflowConflictError):
        # An unverifiable source cannot authorize supplemental recipients or
        # prevent withdrawal and the ordinary roster notices.
        getLogger(__name__).warning("Skipped prior overlap notices: current coordination proof could not be verified.")
        return set()
    hard = {interval for person in projected if person.external_duties for interval in person.external_duties.hard}
    return removed & hard
