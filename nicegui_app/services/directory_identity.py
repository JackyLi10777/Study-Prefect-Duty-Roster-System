"""The directory's single versioned identity/membership writer."""
from datetime import date
from sqlalchemy import update, select
from nicegui_app.persistence.models import PersonRecord, TeamMembershipRecord, PersonMergeRecord, DatedPersonRecord
from nicegui_app.services.workflow_types import WorkflowConflictError


def school_year_fields(today, year_start=None):
    year = (today.year if today.month >= 9 else today.year - 1) if year_start is None else year_start
    if type(year) is not int or not 1 <= year <= 9998:
        raise ValueError("Invalid school year.")
    return {"year_start": year, "starts_on": date(year, 9, 1), "ends_before": date(year + 1, 9, 1)}


def directory_year(session):
    from nicegui_app.services.member_authorization import member_business_time
    return school_year_fields(member_business_time(session).membership_date)["year_start"]


def membership_on(session, person_id, *, on=None, team_id="study_prefects"):
    """The same actual-date boundary for login authority and member commands."""
    on = on or session.info.get("business_date") or date.today()
    rows = session.scalars(select(DatedPersonRecord).where(DatedPersonRecord.id == person_id,
        DatedPersonRecord.team_id == team_id, DatedPersonRecord.starts_on <= on,
        DatedPersonRecord.ends_before > on)).all()
    if len(rows) > 1:
        raise WorkflowConflictError("Overlapping memberships require identity correction.")
    return rows[0] if rows else None


def update_record(session, record, *, expected_version, values):
    """Caller holds BEGIN IMMEDIATE; both version claims share its transaction."""
    merged = session.get(PersonMergeRecord, record.id)
    if merged is not None and merged.active:
        raise WorkflowConflictError("This identity was merged. Use audited identity correction before editing it.")
    person_fields = {key: value for key, value in values.items()
                     if key in {"name_zh", "name_en", "updated_at"}}
    member_fields = {key: value for key, value in values.items()
                     if key not in {"name_zh", "name_en", "updated_at", "version"}}
    person_fields["version"] = expected_version + 1
    claim = session.execute(update(PersonRecord).where(
        PersonRecord.id == record.id, PersonRecord.version == expected_version).values(**person_fields))
    if claim.rowcount != 1:
        raise WorkflowConflictError("The person changed. Review the current record before saving.")
    member_fields["membership_version"] = record.membership_version + 1
    claim = session.execute(update(TeamMembershipRecord).where(
        TeamMembershipRecord.membership_id == record.membership_id,
        TeamMembershipRecord.membership_version == record.membership_version).values(**member_fields))
    if claim.rowcount != 1:
        raise WorkflowConflictError("The membership changed. Review it before saving.")
    session.refresh(record)


def correct_scheduling_profiles(session, edits):
    """Paired, reviewed profile correction under the identity owner's transaction.

    Release selected fixed slots before assigning the final set so a valid
    two-person swap cannot fail on an intermediate unique-index collision.
    Person versions/audit are owned by the enclosing identity correction.
    """
    rows = []
    for edit in edits:
        row = session.get(TeamMembershipRecord, edit["membershipId"])
        if row is None or row.person_id != edit["personId"] or row.membership_version != edit["membershipVersion"]:
            raise WorkflowConflictError("The reviewed membership profile changed.")
        rows.append((row, edit))
    for row, edit in rows:
        if "fixed_general_duty" in edit["selectedFields"]:
            row.fixed_general_duty = "NONE"
    session.flush()
    for row, edit in rows:
        for key in edit["selectedFields"]:
            setattr(row, key, edit["afterProfile"][key])
        row.membership_version += 1
    session.flush()
