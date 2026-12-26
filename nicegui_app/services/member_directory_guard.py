"""Keep legacy directory maintenance from bypassing member review and Head succession."""
import json
from datetime import timedelta
from sqlalchemy import select

from nicegui_app.persistence.models import (AvailabilityReductionRecord, MemberAccountRecord, MemberEmailRecord,
    TeamMembershipRecord)
from nicegui_app.services.operation_context import current_operation_actor
from nicegui_app.services.member_authorization import member_business_time, has_verified_login, head_authority
from nicegui_app.services.workflow_types import WorkflowConflictError


def head_term_overlaps(session, person_id, terms):
    """Dates shared with another Head. Appointment end dates are exclusive."""
    member = TeamMembershipRecord
    others = session.execute(select(member.starts_on, member.ends_before).where(
        member.team_id == "study_prefects", member.role_code == "head", member.active.is_(True),
        member.person_id != person_id, member.starts_on < max(end for _, end in terms),
        member.ends_before > min(start for start, _ in terms)))
    return sorted({(max(start, first).isoformat(), (min(end, stop) - timedelta(days=1)).isoformat())
                   for first, stop in others for start, end in terms if first < end and stop > start})


def _trusted_terms(session, since):
    member = TeamMembershipRecord
    return session.execute(select(member, MemberAccountRecord.id).join(
        MemberAccountRecord, member.person_id == MemberAccountRecord.prefect_id).where(
        MemberAccountRecord.authority == "head", MemberAccountRecord.status == "active",
        MemberAccountRecord.account_kind == "member", has_verified_login(),
        member.role_code == "head", member.team_id == "study_prefects", member.ends_before > since)).all()


def has_current_head(session, day):
    return any(term.active and term.starts_on <= day for term, _ in _trusted_terms(session, day))


def preserve_last_head(session, prefect_id=None, *, on=None, activity=None, suspended=()):
    if would_leave_head_gap(session, prefect_id, on=on, activity=activity, suspended=suspended):
        raise WorkflowConflictError("This change would remove the last usable Head. Complete controlled Head succession first.")


def would_leave_head_gap(session, prefect_id=None, *, on=None, activity=None, suspended=()):
    """Do not remove existing coverage. A term may end naturally or hand over the same day."""
    day = on or member_business_time(session).membership_date
    # The legacy no-argument call archives every selected directory profile.
    archive_directory = prefect_id is None and activity is None and not suspended
    activity = activity or {}
    before, after = set(), set()
    for term, account_id in _trusted_terms(session, day):
        interval = max(day, term.starts_on), term.ends_before
        if term.active:
            before.add(interval)
        # A departure shortens just the term containing day, not a later appointment.
        if (term.person_id == prefect_id and term.starts_on <= day
                or account_id in suspended or archive_directory and term.is_current):
            continue
        if activity.get(term.membership_id, term.active):
            after.add(interval)
    # Only a lost term start or a surviving term end can begin a new gap.
    boundaries = {start for start, _ in before - after} | {end for _, end in after}
    for boundary in boundaries:
        if (any(start <= boundary < end for start, end in before)
                and not any(start <= boundary < end for start, end in after)):
            return True
    return False


def preserve_head_timezone(session, utc_now, current_day, zone):
    """Compare live term IDs at one instant, including the unset-zone UTC fallback."""
    from datetime import timezone
    from zoneinfo import ZoneInfo
    proposed = utc_now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone)).date() if zone else utc_now.date()
    if proposed == current_day:
        return
    for term, _ in _trusted_terms(session, min(current_day, proposed)):
        if term.active and ((term.starts_on <= current_day < term.ends_before)
                            != (term.starts_on <= proposed < term.ends_before)):
            raise WorkflowConflictError("Changing the school timezone would change current Head appointments. Review after the handover.")


def require_reviewed_reduction(session, prefect_id, desired, *, reduction_id=None, membership_id=None):
    """Authorize reductions and return whether the effective weekday set changes."""
    from nicegui_app.services.member_availability import effective_days
    current = set(effective_days(session, prefect_id, membership_id=membership_id))
    if not current - set(desired):
        return current != set(desired)
    # Before collaboration onboarding, preserve the operator's old rehearsal
    # path. Once any account exists, ALL directory reductions need review:
    # omitting a mailbox or disabling the web feature must not become a bypass.
    if (session.get(MemberEmailRecord, prefect_id) is None
            and session.scalar(select(MemberAccountRecord.id).limit(1)) is None):
        return True
    record = session.get(AvailabilityReductionRecord, reduction_id) if reduction_id else None
    actor = current_operation_actor()
    reviewer = session.get(MemberAccountRecord, record.decision_actor_id) if record else None
    from nicegui_app.persistence.models import LoginIdentityRecord
    actor_identity = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == actor.subject,
        LoginIdentityRecord.bound.is_(True), LoginIdentityRecord.enabled.is_(True))) if actor else None
    from nicegui_app.services.directory_identity import membership_on
    head_person = membership_on(session, reviewer.prefect_id, on=member_business_time(session).membership_date) if reviewer else None
    team_head = head_authority(reviewer, head_person) is not None
    selected_year = session.info.get("study_work_admin_year")
    scoped_admin = False
    if selected_year is not None and reviewer and membership_id:
        member = session.get(TeamMembershipRecord, membership_id)
        scoped_admin = bool(team_head and member and member.person_id == prefect_id
                            and member.team_id == "study_prefects" and member.year_start == selected_year)
    if (record is None or record.prefect_id != prefect_id or record.status != "approved"
            or json.loads(record.intent).get("scope") is not None
            or json.loads(record.intent).get("membershipId", membership_id) != membership_id
            or reviewer is None or reviewer.status != "active" or not (team_head if selected_year is None else scoped_admin)
            or actor is None or actor.mode != "member" or actor_identity is None or actor_identity.account_id != reviewer.id
            or actor.command_id != record.decision_command_id
            or set(desired) != current - set(json.loads(record.intent)["removals"])):
        raise WorkflowConflictError("Member availability reductions require an explicit Head-reviewed request; use the member availability review route.")
    return True
