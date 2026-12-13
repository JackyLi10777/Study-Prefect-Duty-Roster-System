"""Keep legacy directory maintenance from bypassing member review and Head succession."""
import json
from sqlalchemy import select

from nicegui_app.persistence.models import (AvailabilityReductionRecord, MemberAccountRecord, MemberEmailRecord,
    DatedPersonRecord, GlobalGrantRecord, TeamMembershipRecord)
from nicegui_app.services.operation_context import current_operation_actor
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.workflow_types import WorkflowConflictError


def preserve_last_head(session, prefect_id=None):
    today = member_business_time(session).membership_date
    usable = set(session.scalars(select(MemberAccountRecord.prefect_id).join(
        DatedPersonRecord, DatedPersonRecord.id == MemberAccountRecord.prefect_id).where(
        MemberAccountRecord.authority == "head", MemberAccountRecord.status == "active",
        DatedPersonRecord.active.is_(True), DatedPersonRecord.role_code == "head", DatedPersonRecord.team_id == "study_prefects",
        DatedPersonRecord.starts_on <= today, DatedPersonRecord.ends_before > today)).all())
    if usable and (prefect_id is None or usable == {prefect_id}):
        raise WorkflowConflictError("This change would remove the last usable Head. Complete controlled Head succession first.")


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
    team_head = bool(reviewer and reviewer.authority == "head" and head_person and head_person.active
                     and head_person.role_code == "head")
    selected_year = session.info.get("study_work_admin_year")
    scoped_admin = False
    if selected_year is not None and reviewer and membership_id:
        grant = session.get(GlobalGrantRecord, (reviewer.id, "system_administrator"))
        member = session.get(TeamMembershipRecord, membership_id)
        scoped_admin = bool(grant and grant.active and member and member.person_id == prefect_id
                            and member.team_id == "study_prefects" and member.year_start == selected_year)
    if (record is None or record.prefect_id != prefect_id or record.status != "approved"
            or json.loads(record.intent).get("scope") is not None
            or json.loads(record.intent).get("membershipId", membership_id) != membership_id
            or reviewer is None or reviewer.status != "active" or not (team_head or scoped_admin)
            or actor is None or actor.mode != "member" or actor_identity is None or actor_identity.account_id != reviewer.id
            or actor.command_id != record.decision_command_id
            or set(desired) != current - set(json.loads(record.intent)["removals"])):
        raise WorkflowConflictError("Member availability reductions require an explicit Head-reviewed request; use the member availability review route.")
    return True
