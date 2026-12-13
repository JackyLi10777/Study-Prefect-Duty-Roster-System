"""Explicit current scheduling-input correction, never historical consent transfer.

The identity-correction owner supplies authorization, serialization, receipts,
audit and notifications. Both people's selected inputs commit atomically. Roles,
membership dates/status, credentials and fairness are deliberately not copied.
"""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from dataclasses import replace
from datetime import date, timedelta
from sqlalchemy import select, delete
from roster_policy import SchoolDay
from roster_core.effective_availability import AvailabilityChange
from roster_core.schedule_draft import edit_draft
from roster_core.publication import correct_publication, effective_occupancy
from nicegui_app.persistence.models import TeamMembershipRecord, PrefectAvailabilityRecord
from nicegui_app.services.effective_availability import project_people, append_changes
from nicegui_app.services.workflow_types import PrefectInput, WorkflowConflictError

PROFILE_FIELDS = {"form", "class_name", "needs_mentoring", "fixed_general_duty"}
DAY_CODES = tuple(day.name for day in SchoolDay)


def inventory(session, sides):
    result = []
    for side in sides:
        for row in side["memberships"]:
            if row["team_id"] != "study_prefects":
                continue
            days = sorted(session.scalars(select(PrefectAvailabilityRecord.day).where(
                PrefectAvailabilityRecord.membership_id == row["membership_id"])))
            result.append({"membershipId": row["membership_id"], "personId": row["person_id"],
                "yearStart": row["year_start"], "membershipVersion": row["membership_version"],
                "startsOn": row["starts_on"], "endsBefore": row["ends_before"],
                "active": row["active"], "role": row["role_code"],
                "profile": {key: row[key] for key in sorted(PROFILE_FIELDS)}, "baseline": days})
    return sorted(result, key=lambda row: (row["personId"], row["yearStart"]))


def _days(value, *, dated=False):
    codes = (*DAY_CODES, "SATURDAY", "SUNDAY") if dated else DAY_CODES
    if (type(value) is not list or not value or len(set(value)) != len(value)
            or any(type(day) is not str or day not in codes for day in value)):
        raise ValueError("Select distinct explicit weekdays.")
    return value


def preview(workflow, session, before, target, values):
    if set(values)-{"adjustments"} != {"targetId", "memberships", "datedChanges"}:
        raise ValueError("Provide explicit membership edits and date-scoped changes.")
    rows = inventory(session, (before, target))
    known = {row["membershipId"]: row for row in rows}
    edits, dated = values["memberships"], values["datedChanges"]
    if (type(edits) is not list or len(edits) > 2 or type(dated) is not list or len(dated) > 20
            or not edits and not dated):
        raise ValueError("Select one or two profiles and/or at most twenty explicit date changes.")
    normalized, seen, changes = [], set(), []
    all_days = (*DAY_CODES, "SATURDAY", "SUNDAY")

    def membership(identity):
        if type(identity) is not str or identity not in known:
            raise ValueError("Choose a membership belonging to one of the reviewed people.")
        return known[identity]

    def change(row, profile, weekdays, allowed, start, end, permanent):
        if type(allowed) is not bool:
            raise ValueError("Explicitly choose available or unavailable.")
        for day in weekdays:
            # Preview ordinals never become committed ordering evidence.
            changes.append({"membershipId": row["membershipId"], "personId": row["personId"],
                "ruleProfile": profile, "weekday": all_days.index(day), "allowed": allowed,
                "start": start.isoformat(), "end": end.isoformat(), "permanent": permanent})

    for edit in edits:
        if type(edit) is not dict or set(edit) != {"membershipId", "profile", "baselineChanges"}:
            raise ValueError("Each edit requires its membership, selected profile fields and baseline changes.")
        row = membership(edit["membershipId"])
        if row["membershipId"] in seen:
            raise ValueError("Review each membership once.")
        seen.add(row["membershipId"])
        profile, baseline = edit["profile"], edit["baselineChanges"]
        if baseline:
            from nicegui_app.services.questionnaire_availability import reject_recurring_write
            reject_recurring_write(session, row['membershipId'])
        if (type(profile) is not dict or set(profile)-PROFILE_FIELDS or type(baseline) is not list
                or len(baseline) > 5 or not profile and not baseline):
            raise ValueError("Choose scheduling fields; roles, status, authority and history are not profile fields.")
        after = {**row["profile"], **profile}
        if (type(after["class_name"]) is not str or not 1 <= len(after["class_name"].strip()) <= 16
                or type(after["needs_mentoring"]) is not bool):
            raise ValueError("Use a class label and an explicit mentoring choice.")
        days, touched = set(row["baseline"]), set()
        for delta in baseline:
            if type(delta) is not dict or set(delta) != {"weekday", "allowed"}:
                raise ValueError("A baseline change needs an explicit weekday and availability.")
            day = _days([delta["weekday"]])[0]
            if day in touched:
                raise ValueError("Do not repeat a baseline weekday.")
            touched.add(day)
            change(row, "weekly", [day], delta["allowed"], date.fromisoformat(row["startsOn"]),
                date.fromisoformat(row["endsBefore"])-timedelta(days=1), True)
            days.add(day) if delta["allowed"] else days.discard(day)
        workflow._validate_prefect_input(PrefectInput(name_zh=next(side["person"]["name_zh"] for side in (before,target)
            if side["person"]["id"] == row["personId"]), role_code=row["role"], available_days=tuple(sorted(days)), **after))
        normalized.append({**row, "afterProfile": after, "afterBaseline": sorted(days),
            "selectedFields": sorted(profile), "touchedWeekdays": sorted(touched)})
    scopes = set()
    for delta in dated:
        if type(delta) is not dict or set(delta) != {"membershipId", "ruleProfile", "start", "end", "weekdays", "allowed"}:
            raise ValueError("Supply the membership, rule profile, inclusive dates, weekdays and explicit availability.")
        row = membership(delta["membershipId"])
        if delta["ruleProfile"] not in {"weekly", "cp"}:
            raise ValueError("Select Regular or CP rule scope explicitly.")
        start, end = date.fromisoformat(delta["start"]), date.fromisoformat(delta["end"])
        if not date.fromisoformat(row["startsOn"]) <= start <= end < date.fromisoformat(row["endsBefore"]):
            raise ValueError("The inclusive date range must belong to the selected school-year membership.")
        weekdays = _days(delta["weekdays"], dated=True)
        requested = {(row["membershipId"], delta["ruleProfile"], start+timedelta(days=offset))
            for offset in range((end-start).days+1) if all_days[(start+timedelta(days=offset)).weekday()] in weekdays}
        if not requested or requested & scopes:
            raise ValueError("Choose non-empty, non-overlapping date scopes; ordering within a review is not implicit policy.")
        scopes.update(requested)
        change(row, delta["ruleProfile"], weekdays, delta["allowed"], start, end, False)
    affected_members = {item["membershipId"] for item in changes} | seen
    selected_rows = [known[identity] for identity in affected_members]
    if len({row["yearStart"] for row in selected_rows}) != 1:
        raise ValueError("One correction must use one explicit school year.")
    # Apply profiles simultaneously when checking fixed Assist ownership.
    after_by_member = {row["membershipId"]:row["afterProfile"] for row in normalized}
    fixed, blockers = {}, []
    for member in session.scalars(select(TeamMembershipRecord).where(TeamMembershipRecord.team_id == "study_prefects",
            TeamMembershipRecord.year_start == selected_rows[0]["yearStart"], TeamMembershipRecord.active.is_(True))):
        day = after_by_member.get(member.membership_id, {}).get("fixed_general_duty", member.fixed_general_duty)
        if member.role_code == "assistant_head" and day != "NONE":
            if day in fixed:
                blockers.append("assist_weekday_already_owned")
            fixed[day] = member.membership_id
    review = {"memberships": rows, "edits": normalized, "changes": changes,
        "blockers": sorted(set(blockers)), "publishedInputs": [], "assignmentConflicts": [],
        "historicalApprovalsUnchanged": True, "rolesAndAccountsUnchanged": True}
    review["adjustments"] = list(values.get("adjustments",[]))
    review["reviewedPeople"] = [before["person"]["id"],target["person"]["id"]]
    review["yearStart"] = selected_rows[0]["yearStart"]
    prepare(workflow,session,review,parent_command="identity-input-preview",preview_only=True)
    if review["assignmentConflicts"]:
        review["blockers"].append("coordinate_scheduling_correction")
    return review


def assignment_inventory(workflow, session, people):
    from nicegui_app.services.dated_document import service_display_fields
    return [{"scheduleId":value.identity.value,"version":value.version,
        "seat":{"date":cell.key.duty_date.isoformat(),"post":cell.key.business.value,"seatIndex":cell.key.seat_index,
                **service_display_fields(value.plan, cell.key)},
        "personId":cell.prefect_id,"personName":cell.prefect_name}
        for value in workflow._current_publications(session) if value.status == "published"
        for cell in value.plan.cells if cell.state == "assigned" and cell.prefect_id in people]


def prepare(workflow,session,review,*,parent_command,preview_only):
    """Complete replacement sets use the same publication transaction owner.

    Preview evidence is never serialized as a publication. After storing actual
    input facts, prepare again from the real resolver before writing children.
    """
    from nicegui_app.services.system_occupancy import intent
    from nicegui_app.services.identity_attribution import _inputs
    from nicegui_app.services import member_availability_coordination as publications
    from nicegui_app.persistence.member_retention import current_retentions
    from nicegui_app.services.member_security import digest
    from roster_core.schedule_draft import encode_draft
    touched_people = {row["personId"] for row in (*review["edits"],*review["changes"])}
    current = workflow._current_publications(session)
    by_id = {value.identity.value:value for value in current}
    selected = {}
    if review["adjustments"]:
        for identity,version,key,person in intent(review["adjustments"]):
            value = by_id.get(identity)
            if value is None or value.status != "published" or value.version != version:
                raise WorkflowConflictError("A selected published assignment changed; review again.")
            cell = next((cell for cell in value.plan.cells if cell.key == key),None)
            if (cell is None or cell.state != "assigned" or cell.prefect_id not in review["reviewedPeople"]
                    or value.plan.policy_ref.year_start != review["yearStart"] or cell.prefect_id == person):
                raise ValueError("Select an actual change to a reviewed person's duty in this school year.")
            selected.setdefault(identity,{})[key] = person
    unaffected = tuple(value for value in current if value.identity.value not in selected)
    prepared = []
    def inputs(plan, identity, values):
        people,leaves,occupied = _inputs(workflow,session,plan,exclude=identity,current=values,activity=None)
        return (projected(session,people,plan.schedule,review) if preview_only else people),leaves,occupied
    for identity,changes in selected.items():
        value = by_id[identity]
        people,leaves,occupied = inputs(value.plan,value.identity,unaffected)
        try:
            corrected = correct_publication(value,changes,people=people,leaves=leaves,occupied=occupied,
                retained_weekdays=current_retentions(session,value),reason="Explicit scheduling input attribution correction",
                command_id=publications.child_command(parent_command,identity),
                **ordinary_history_arguments(value.plan, unaffected, exclude=value.identity, session=session))
            prepared.append((value,corrected))
        except ValueError as error:
            if not preview_only:
                raise
            review["assignmentConflicts"].append({"scheduleId":identity,"detail":str(error)})
    final = tuple({**by_id,**{value.identity.value:value for _,value in prepared}}.values())
    try:
        effective_occupancy(final)
    except ValueError as error:
        if not preview_only:
            raise
        review["assignmentConflicts"].append({"scheduleId":"complete replacement set","detail":str(error)})
    for publication in current:
        if publication.status != "published" or (publication.identity.value not in selected and not any(
                cell.state == "assigned" and cell.prefect_id in touched_people for cell in publication.plan.cells)):
            continue
        value = next((new for _,new in prepared if new.identity == publication.identity),publication)
        people,leaves,occupied = inputs(value.plan,value.identity,final)
        if preview_only:
            review["publishedInputs"].append([publication.identity.value, publication.version, digest(encode_draft(publication.plan))])
        try:
            from roster_core.publication import continuing_questionnaire_people
            people = continuing_questionnaire_people(value, {}, people)
            validated = edit_draft(value.plan, {}, people=people, leaves=leaves, occupied=occupied,
                **ordinary_history_arguments(value.plan, final, exclude=value.identity, session=session))
            if getattr(validated, "ordinary_history", None) is not None:
                prepared = [(old, replace(new, plan=replace(new.plan, ordinary_history=validated.ordinary_history)))
                    if new.identity == value.identity else (old, new) for old, new in prepared]
        except ValueError as error:
            if not preview_only:
                raise
            review["assignmentConflicts"].append({"scheduleId":publication.identity.value, "detail":str(error)})
    if preview_only:
        review["preparedPublications"] = [{"scheduleId":value.identity.value,"beforeVersion":old.version,"afterVersion":value.version,
            "proposedDocumentDigest":digest(encode_draft(value.plan))}
            for old,value in prepared]
    return prepared


def projected(session, people, schedule, review):
    """Use the shared date resolver, not weekday folding or persisted previews."""
    applicable = [row for row in review["edits"] if all(row["startsOn"] <= day.isoformat() < row["endsBefore"] for day in schedule.dates)]
    by_person = {row["personId"]: row for row in applicable}
    people = tuple(replace(person, **by_person[person.id]["afterProfile"]) if person.id in by_person else person for person in people)
    identities = {person.id for person in people}
    profile = "cp" if schedule.mode.value == "cp" else "weekly"
    changes = [AvailabilityChange(row["personId"], row["weekday"], row["allowed"], index+1,
        "identity-input-preview", start=date.fromisoformat(row["start"]), end=date.fromisoformat(row["end"]))
        for index, row in enumerate(review["changes"]) if row["ruleProfile"] == profile and row["personId"] in identities]
    return project_people(session, people, schedule.dates, rule_profile=profile, preview_changes=changes)


def store(workflow, session, review, *, command_id):
    from nicegui_app.services.directory_identity import correct_scheduling_profiles
    from nicegui_app.persistence.member_exchanges import mark_recheck_people
    if review["blockers"]:
        raise WorkflowConflictError("Resolve scheduling-input impacts before committing this correction.")
    from nicegui_app.services.questionnaire_availability import reject_recurring_write
    for edit in review['edits']:
        if edit['touchedWeekdays']:
            reject_recurring_write(session, edit['membershipId'])
    for change in review['changes']:
        if change['permanent']:
            reject_recurring_write(session, change['membershipId'])
    correct_scheduling_profiles(session, review["edits"])
    for edit in review["edits"]:
        if not edit["touchedWeekdays"]:
            continue
        session.execute(delete(PrefectAvailabilityRecord).where(PrefectAvailabilityRecord.membership_id == edit["membershipId"]))
        session.add_all([PrefectAvailabilityRecord(prefect_id=edit["personId"], membership_id=edit["membershipId"], day=day)
            for day in edit["afterBaseline"]])
    session.flush()
    for change in review["changes"]:
        append_changes(session, change["personId"], [change["weekday"]], change["allowed"], now=workflow._now(),
            rule_profile=change["ruleProfile"], start=None if change["permanent"] else date.fromisoformat(change["start"]),
            end=None if change["permanent"] else date.fromisoformat(change["end"]), command_id=command_id,
            membership_id=change["membershipId"])
    mark_recheck_people(session, {row["personId"] for row in (*review["edits"], *review["changes"])})
    session.flush()
