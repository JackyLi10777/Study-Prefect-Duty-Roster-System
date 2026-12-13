"""Reviewed attribution using existing identities, revisions and command owners.

Historical actors are not aliases. A correction can retain a fact under its
original person, or append an ordinary validated assignment revision. It never
turns an old consent into consent by the other account.
"""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from dataclasses import replace
import hashlib
from nicegui_app.services.member_authorization import member_business_time

from sqlalchemy import select
from roster_core.dated_draft import DutyCommitment
from roster_core.publication import correct_publication, effective_occupancy
from roster_core.schedule_draft import edit_draft, encode_draft
from roster_policy.configurable import row_for_seat
from nicegui_app.services.dated_document import service_display_fields
from nicegui_app.persistence.models import (
    DatedDraftCurrentRecord, PersonSourceMappingRecord,
    TeamMembershipRecord, MemberAccountRecord, LeaveDeclarationRecord,
)
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.services import member_availability_coordination as publications
from nicegui_app.services.effective_availability import project_people
from nicegui_app.services.member_security import digest
from nicegui_app.services.workflow_types import WorkflowConflictError


def resource_key(kind, *parts):
    return kind + ":" + digest(parts)


def inventory(workflow, session, before, target, *, separating, related=()):
    """Every current resource has an explicit choice; no name-based matching."""
    source_id, target_id = before["person"]["id"], target["person"]["id"]
    sides = (before, target, *related)
    identities = tuple(side["person"]["id"] for side in sides)
    items = []

    def add(kind, identity, ref, evidence, choices):
        item = {"key": resource_key(kind, identity, ref), "kind": kind, "personId": identity,
                "reference": ref, "evidence": evidence, "choices": list(choices)}
        items.append(item)
        return item

    for side in sides:
        identity = side["person"]["id"]
        for row in side["memberships"]:
            choices = (("KEEP_STATE", "ACTIVATE", "DEACTIVATE") if separating or identity not in (source_id,target_id) else
                ("DEACTIVATE",) if identity == source_id else ("KEEP_STATE",))
            add("membership", identity, row["membership_id"], row, choices)
        for row in side["mappings"]:
            add("mapping", identity, [row["namespace"], row["source_key"]], row,
                identities if separating or related else (target_id,))
        if side["account"]:
            # Preserve zero-or-one account/person and the original actor IDs.
            # Login transfer remains its own holder-verified ceremony.
            add("account", identity, side["account"]["id"],
                {"account": side["account"], "logins": side["logins"], "grants": side["grants"], "mailbox": side["mailbox"]},
                ("KEEP_BOUND", "SUSPEND_BOUND"))
        elif side["mailbox"]:
            add("mailbox", identity, identity, side["mailbox"], ("KEEP_BOUND",))
        for kind in ("requests", "obligations", "availabilityRequests", "fairness", "leaves"):
            for row in side[kind]:
                choices = ("KEEP_ORIGINAL",)
                if kind == "leaves" and row["active"]:
                    for other_side in sides:
                        destination = other_side["person"]["id"]
                        if destination == identity:
                            continue
                        collision = any(item["week_start"] == row["week_start"] and item["day"] == row["day"] for item in other_side["leaves"])
                        choices += (("REPLACE_TARGET:"+destination) if collision else destination,)
                add(kind, identity, row["id"], row, choices)
                if kind == "obligations":
                    for role, owner in enumerate(row["ownership"]["people"]):
                        if owner == identity:
                            add("obligation_owner", identity, [row["id"], role], row, identities)
        # Revisions are evidence, not extra current duties to reassign/count.
        add("history", identity, identity,
            {key: side[key] for key in ("dated_draft_revisions", "publication_revisions")}, ("KEEP_EVIDENCE",))

    current = workflow._current_publications(session)
    documents = []
    for value in current:
        if value.status == "published":
            documents.append(("publication", value.identity.value, value.version, value.plan))
    for identity in session.scalars(select(DatedDraftCurrentRecord.schedule_id).order_by(DatedDraftCurrentRecord.schedule_id)):
        # Published/withdrawn source drafts are not another editable arrangement.
        try:
            workflow._require_editable_publication_draft(session, identity)
        except WorkflowConflictError:
            continue
        value = workflow._read_dated_draft(session, identity)
        documents.append(("draft", identity, value.version, value.draft))
    for kind, schedule, version, plan in documents:
        for cell in plan.cells:
            if cell.state != "assigned" or cell.prefect_id not in identities:
                continue
            row = row_for_seat(plan.schedule, cell.key)
            add(kind, cell.prefect_id, [schedule, cell.key.value],
                {"scheduleId": schedule, "version": version, "date": cell.key.duty_date.isoformat(),
                 "post": cell.key.business.value, "seatIndex": cell.key.seat_index,
                 **service_display_fields(plan, cell.key),
                 "name": cell.prefect_name, "start": row.service.start, "end": row.service.end,
                 "documentDigest": digest(encode_draft(plan))}, identities)
    return sorted(items, key=lambda item: item["key"])


def validate_choices(items, choices):
    if type(choices) is not dict or any(type(key) is not str or type(value) is not str for key, value in choices.items()):
        raise ValueError("Supply explicit resource dispositions.")
    known = {item["key"]: item for item in items}
    if set(choices) - set(known):
        raise WorkflowConflictError("The reviewed resources changed. Reload the attribution inventory.")
    return [{"code": "choose_attribution", "key": item["key"], "kind": item["kind"], "reference": item["reference"]}
            for item in items if choices.get(item["key"]) not in item["choices"]]


def membership_activity(items, choices):
    return {item["reference"]: choices[item["key"]] == "ACTIVATE" for item in items
            if item["kind"] == "membership" and choices[item["key"]] in {"ACTIVATE", "DEACTIVATE"}}


def ownership_changes(items, choices):
    changes = {}
    for item in items:
        if item["kind"] != "obligation_owner":
            continue
        identity, role = item["reference"]
        value = changes.setdefault(identity, {"before": item["evidence"],
            "people": list(item["evidence"]["ownership"]["people"])})
        value["people"][role] = choices[item["key"]]
    return {key: value for key, value in changes.items()
            if value["people"] != value["before"]["ownership"]["people"]}


def ownership_conflicts(workflow, session, items, choices):
    from roster_core.publication import PublicationId
    from nicegui_app.persistence.models import MemberExchangeRecord
    from nicegui_app.services.member_exchange_validation import seat, seat_value
    import json
    conflicts = []
    for identity, value in ownership_changes(items, choices).items():
        row = value["before"]
        if len(set(value["people"])) != 2:
            conflicts.append({"obligationId": identity, "code": "distinct_obligation_owners_required"})
        if row["status"] in {"FULFILLED", "WAIVED", "CANCELLED"}:
            conflicts.append({"obligationId": identity, "code": "closed_obligation_is_historical"})
        first = session.get(MemberExchangeRecord, identity)
        key = seat(seat_value(json.loads(first.document)["after"][0]))
        current = workflow._read_publication(session, PublicationId(first.schedule_id))
        cell = next((cell for cell in current.plan.cells if cell.key == key and cell.state == "assigned"), None)
        proposed_owner = cell.prefect_id if cell else None
        for item in items:
            if item["kind"] == "publication" and item["reference"] == [first.schedule_id, key.value]:
                proposed_owner = choices[item["key"]]
        if current.status != "published" or proposed_owner != value["people"][1]:
            conflicts.append({"obligationId": identity, "code": "attribute_first_cover_with_entitled_owner"})
    return conflicts


def store_ownership(workflow, session, items, choices, *, actor, command_id):
    from nicegui_app.persistence.models import ReciprocalObligationRecord, MemberExchangeRecord, PersonNoticeRecord, MemberNotificationRecord
    from nicegui_app.persistence.member_exchanges import ACTIVE, finish
    from nicegui_app.persistence.reciprocal import transition
    from nicegui_app.services.obligation_ownership import ACTION
    from nicegui_app.services.member_reversals import related_requests
    from roster_core.publication import PublicationId
    from nicegui_app.persistence.member_exchanges import assignment
    from nicegui_app.services.member_exchange_validation import seat, seat_value
    import json
    receipts = []
    for identity, value in ownership_changes(items, choices).items():
        obligation = session.get(ReciprocalObligationRecord, identity)
        first = session.get(MemberExchangeRecord, identity)
        for pending in session.scalars(related_requests(identity).where(MemberExchangeRecord.status.in_(ACTIVE))).all():
            finish(session, pending, "INVALIDATED", actor_id=actor.account.id, basis="identity_correction",
                command_id=command_id, now=workflow._now(), evidence={"cause": "current_obligation_owners_changed"})
        for request_id in (obligation.return_request_id, obligation.waiver_request_id):
            pending = session.get(MemberExchangeRecord, request_id) if request_id else None
            if pending and pending.status in ACTIVE:
                finish(session, pending, "INVALIDATED", actor_id=actor.account.id, basis="identity_correction",
                    command_id=command_id, now=workflow._now(), evidence={"cause": "current_obligation_owners_changed"})
        # Keep an effective return's immutable binding for explicit reconfirmation.
        # Pending proposals do not survive ownership changes.
        previous_return = json.loads(obligation.return_document) if obligation.return_document else None
        obligation.return_request_id = previous_return["requestId"] if previous_return else None
        obligation.waiver_request_id = None
        current = workflow._read_publication(session, PublicationId(first.schedule_id))
        current_cover = assignment(current, seat(seat_value(json.loads(first.document)["after"][0])))
        if current.status != "published" or current_cover["personId"] != value["people"][1]:
            raise WorkflowConflictError("Attribute the current first-cover seat to its entitled person in the same review.")
        proof = {"obligationId": identity, "ownershipVersion": obligation.version + 1,
                 "people": value["people"], "originDigest": digest(json.loads(first.document)),
                 "firstCover": {"scheduleId": current.identity.value, "version": current.version, "assignment": current_cover}}
        transition(session, obligation, "UNFULFILLED" if obligation.exception_version else "NEEDS_COORDINATION" if previous_return else "WAITING_RETURN", ACTION,
            actor_id=actor.account.id, basis="identity_correction", command_id=command_id, now=workflow._now(),
            evidence={"ownership": proof, "previousPeople": value["before"]["ownership"]["people"],
                      "historicalConsentTransferred": False})
        obligation.obligor_person_id, obligation.entitled_person_id = value["people"]
        obligation.ownership_version = obligation.version
        notified = {first.applicant_id, first.recipient_id, *value["before"]["ownership"]["accounts"]}
        for account in session.scalars(select(MemberAccountRecord).where(MemberAccountRecord.prefect_id.in_(value["people"]))):
            if account.id not in notified:
                session.add(MemberNotificationRecord(scope="reciprocal", request_id=identity, version=obligation.version,
                    account_id=account.id, kind=obligation.status, created_at=workflow._now()))
        recipients = set(value["people"] + value["before"]["ownership"]["people"])
        membership_date = member_business_time(session).membership_date
        recipients.update(session.scalars(select(TeamMembershipRecord.person_id).where(
            TeamMembershipRecord.team_id == "study_prefects", TeamMembershipRecord.active.is_(True),
            TeamMembershipRecord.role_code == "head", TeamMembershipRecord.starts_on <= membership_date,
            TeamMembershipRecord.ends_before > membership_date)))
        for person in recipients:
            session.add(PersonNoticeRecord(event_id=digest([command_id, identity, ACTION]), person_id=person,
                kind="obligation_ownership_corrected", command_id=command_id, created_at=workflow._now()))
        receipts.append(proof)
    session.flush()
    return receipts


def membership_conflicts(session, activity):
    """Reactivation cannot silently reclaim a fixed Assist weekday from its owner."""
    if not any(activity.values()):
        return []
    rows = session.scalars(select(TeamMembershipRecord).where(
        TeamMembershipRecord.role_code == "assistant_head", TeamMembershipRecord.fixed_general_duty != "NONE")
        .order_by(TeamMembershipRecord.membership_id)).all()
    active = [row for row in rows if activity.get(row.membership_id, row.active)]
    conflicts = []
    for row in active:
        if row.active or not activity.get(row.membership_id):
            continue
        for owner in active:
            if (owner.membership_id != row.membership_id and owner.team_id == row.team_id
                    and owner.year_start == row.year_start and owner.fixed_general_duty == row.fixed_general_duty
                    and owner.starts_on < row.ends_before and row.starts_on < owner.ends_before):
                conflicts.append({"membershipId": row.membership_id, "ownerMembershipId": owner.membership_id,
                    "weekday": row.fixed_general_duty, "ownerPersonId": owner.person_id})
    return conflicts


def leave_moves(items, choices):
    return [(item, choices[item["key"]].removeprefix("REPLACE_TARGET:")) for item in items
        if item["kind"] == "leaves" and choices[item["key"]] != "KEEP_ORIGINAL"]


def leave_conflicts(session, items, choices):
    conflicts = []
    incoming = set()
    for item, target in leave_moves(items, choices):
        row = item["evidence"]
        key = (target,row["week_start"],row["day"])
        if key in incoming:
            conflicts.append({"sourceLeaveId":item["reference"],"code":"multiple_leaves_for_target_date"})
        incoming.add(key)
        from datetime import date
        collision = session.scalar(select(LeaveDeclarationRecord.id).where(
            LeaveDeclarationRecord.prefect_id == target,
            LeaveDeclarationRecord.week_start == date.fromisoformat(row["week_start"]), LeaveDeclarationRecord.day == row["day"]))
        if collision is not None and not choices[item["key"]].startswith("REPLACE_TARGET:"):
            conflicts.append({"sourceLeaveId": item["reference"], "targetLeaveId": collision,
                "code": "review_existing_target_leave"})
    return conflicts


def _inputs(workflow, session, plan, *, exclude, current, activity, moved_leaves=()):
    people, leaves, _ = workflow._publication_inputs(session, plan, exclude=exclude, publications=current)
    if activity:
        # Pure read projection: previews never temporarily update a membership.
        projected = workflow._active_prefects(session, dates=plan.schedule.dates, membership_activity=activity)
        profile = "cp" if plan.schedule.mode.value == "cp" else "weekly"
        projected = project_people(session, projected, plan.schedule.dates, rule_profile=profile, membership_activity=activity)
        if profile == "cp":
            from nicegui_app.services.cp_workflow import cp_inputs
            people = cp_inputs(projected, current, plan.schedule.dates, (), year_start=plan.policy_ref.year_start, exclude=exclude)[0]
        else:
            from nicegui_app.services.publication_types import people_with_publication_fairness
            people = people_with_publication_fairness(projected, current, session=session)
    from nicegui_app.services.custom_workflow import context_dates
    dates = (set(context_dates(plan.schedule.dates)) if getattr(plan, "custom", None) is not None
             and plan.schedule.mode.value == "weekly" else set(plan.schedule.dates))
    occupied = tuple(DutyCommitment.from_occupied(item) for item in effective_occupancy(current)
                     if item.schedule_id != exclude and item.duty_date in dates)
    # Include leaves for a reactivated person, too; never borrow another profile's availability.
    if activity and plan.schedule.mode.value != "cp":
        from datetime import timedelta
        from roster_policy import SchoolDay
        first, last = min(dates), max(dates)
        first, last = first-timedelta(days=first.weekday()), last-timedelta(days=last.weekday())
        declared = session.execute(select(LeaveDeclarationRecord.prefect_id, LeaveDeclarationRecord.week_start, LeaveDeclarationRecord.day)
            .where(LeaveDeclarationRecord.active.is_(True), LeaveDeclarationRecord.week_start.between(first, last)))
        leaves = tuple((person, monday+timedelta(days=int(SchoolDay[day]))) for person, monday, day in declared)
        if getattr(plan, "custom", None) is not None:
            leaves += tuple(plan.custom.unavailability)
    elif activity:
        leaves = tuple(plan.leaves)
    if plan.schedule.mode.value != "cp" and moved_leaves:
        from datetime import date, timedelta
        from roster_policy import SchoolDay
        outgoing, incoming = set(), set()
        for item, target in moved_leaves:
            row = item["evidence"]
            day = date.fromisoformat(row["week_start"]) + timedelta(days=int(SchoolDay[row["day"]]))
            outgoing.add((item["personId"], day))
            if day in plan.schedule.dates:
                incoming.add((target, day))
        leaves = (set(leaves) - outgoing) | incoming
    # Inactive former people can retain historical leave records; those are
    # not live constraints for a different current membership/person snapshot.
    ids = {person.id for person in people}
    leaves = tuple(sorted(pair for pair in leaves if pair[0] in ids and pair[1] in plan.schedule.dates))
    return people, leaves, occupied


def prepare(workflow, session, items, choices, *, parent_command, activity):
    """Validate whole replacement sets; unchanged evidence is not re-created."""
    current = workflow._current_publications(session)
    moved_leaves = leave_moves(items, choices)
    changed_publications, changed_drafts, proofs = [], [], []
    grouped = {}
    for item in items:
        if item["kind"] in {"publication", "draft"} and choices[item["key"]] != item["personId"]:
            grouped.setdefault((item["kind"], item["evidence"]["scheduleId"]), []).append(item)
    by_id = {value.identity.value: value for value in current}
    # Remove outgoing arrangements for the complete batch, then validate the final
    # set below. This permits an atomic cross-roster swap, not duplicate occupancy.
    outgoing = {identity for kind, identity in grouped if kind == "publication"}
    unaffected = tuple(value for value in current if value.identity.value not in outgoing)
    for (kind, identity), selected in sorted(grouped.items()):
        value = by_id[identity] if kind == "publication" else workflow._read_dated_draft(session, identity)
        plan = value.plan if kind == "publication" else value.draft
        if any(item["evidence"]["version"] != value.version for item in selected):
            raise WorkflowConflictError("A reviewed roster changed.")
        keys = {cell.key.value: cell.key for cell in plan.cells}
        changes = {keys[item["reference"][1]]: choices[item["key"]] for item in selected}
        inputs = _inputs(workflow, session, plan, exclude=value.identity if kind == "publication" else None,
                         current=unaffected, activity=activity, moved_leaves=moved_leaves)
        people, leaves, occupied = inputs
        if kind == "publication":
            updated = correct_publication(value, changes, people=people, leaves=leaves, occupied=occupied,
                retained_weekdays=current_retentions(session, value), reason="Explicit identity attribution correction",
                command_id=publications.child_command(parent_command, identity),
                **ordinary_history_arguments(plan, unaffected, exclude=value.identity, session=session))
            changed_publications.append((value, updated))
            plan_after = updated.plan
        else:
            plan_after = edit_draft(plan, changes, people=people, leaves=leaves, occupied=occupied,
                **ordinary_history_arguments(plan, unaffected, session=session))
            changed_drafts.append((value, plan_after))
        proofs.append([kind, identity, value.version, digest(encode_draft(plan_after))])
    final = tuple({**by_id, **{value.identity.value: value for _, value in changed_publications}}.values())
    effective_occupancy(final)
    for index, (old, value) in enumerate(changed_publications):
        people, leaves, occupied = _inputs(workflow, session, value.plan, exclude=value.identity, current=final, activity=activity, moved_leaves=moved_leaves)
        from roster_core.publication import continuing_questionnaire_people
        people = continuing_questionnaire_people(value, {}, people)
        validated = edit_draft(value.plan, {}, people=people, leaves=leaves, occupied=occupied,
            **ordinary_history_arguments(value.plan, final, exclude=value.identity, session=session))
        if getattr(validated, "ordinary_history", None) is not None:
            changed_publications[index] = (old, replace(value,
                plan=replace(value.plan, ordinary_history=validated.ordinary_history)))
    for index, (old, plan) in enumerate(changed_drafts):
        people, leaves, occupied = _inputs(workflow, session, plan, exclude=None, current=final, activity=activity, moved_leaves=moved_leaves)
        validated = edit_draft(plan, {}, people=people, leaves=leaves, occupied=occupied,
            **ordinary_history_arguments(plan, final, session=session))
        if getattr(validated, "ordinary_history", None) is not None:
            changed_drafts[index] = (old, replace(plan, ordinary_history=validated.ordinary_history))
    if moved_leaves:
        # A transferred absence must not silently invalidate an untouched
        # effective duty. Explicitly coordinate its ownership in the same review.
        from datetime import date, timedelta
        from roster_policy import SchoolDay
        affected = {(target, date.fromisoformat(item["evidence"]["week_start"])
            + timedelta(days=int(SchoolDay[item["evidence"]["day"]]))) for item, target in moved_leaves}
        for value in final:
            if value.status == "published" and value.plan.schedule.mode.value != "cp" and any(
                    (cell.prefect_id, cell.key.duty_date) in affected for cell in value.plan.cells if cell.state == "assigned"):
                people, leaves, occupied = _inputs(workflow, session, value.plan, exclude=value.identity,
                    current=final, activity=activity, moved_leaves=moved_leaves)
                from roster_core.publication import continuing_questionnaire_people
                people = continuing_questionnaire_people(value, {}, people)
                edit_draft(value.plan, {}, people=people, leaves=leaves, occupied=occupied,
                    **ordinary_history_arguments(value.plan, final, exclude=value.identity, session=session))
    return changed_publications, changed_drafts, proofs


def store_leaves(workflow, session, items, choices):
    """Apply the complete reviewed replacement set, including a two-way swap."""
    effects, incoming, touched = {}, [], set()
    for item, target in leave_moves(items, choices):
        row = session.get(LeaveDeclarationRecord, item["reference"])
        if not row.active or row.version != item["evidence"]["version"]:
            raise WorkflowConflictError("The reviewed leave changed. Review attribution again.")
        effects[row.id] = [row, False, row.reason]
        incoming.append((item, target, row.week_start, row.day, row.reason))
        touched.update((row.prefect_id, target))
    for item, target, monday, day, reason in incoming:
        existing = session.scalar(select(LeaveDeclarationRecord).where(LeaveDeclarationRecord.prefect_id == target,
            LeaveDeclarationRecord.week_start == monday, LeaveDeclarationRecord.day == day))
        replacing = choices[item["key"]].startswith("REPLACE_TARGET:")
        if bool(existing) != replacing:
            raise WorkflowConflictError("Target leave changed; review the explicit replacement again.")
        if existing:
            effects[existing.id] = [existing, True, reason]
        else:
            session.add(LeaveDeclarationRecord(prefect_id=target, week_start=monday, day=day,
                reason=reason, active=True, version=1, created_at=workflow._now(), updated_at=workflow._now()))
    for row, active, reason in effects.values():
        row.active, row.reason = active, reason
        row.version, row.updated_at = row.version+1, workflow._now()
    return touched


def store_resources(workflow, session, items, choices, *, command_id):
    from nicegui_app.persistence.member_exchanges import mark_recheck_people
    touched = set()
    for item in items:
        choice, kind, ref = choices[item["key"]], item["kind"], item["reference"]
        touched.add(item["personId"])
        if kind == "membership" and choice != "KEEP_STATE":
            row = session.get(TeamMembershipRecord, ref)
            desired = choice == "ACTIVATE"
            if row.active != desired:
                row.active = desired
                row.membership_version += 1
        elif kind == "mapping" and choice != item["personId"]:
            row = session.get(PersonSourceMappingRecord, tuple(ref))
            row.person_id, row.command_id = choice, command_id
            row.version += 1
        elif kind == "account" and choice == "SUSPEND_BOUND":
            row = session.get(MemberAccountRecord, ref)
            if row.status != "suspended":
                row.status, row.command_id = "suspended", command_id
                row.version += 1
    touched.update(store_leaves(workflow, session, items, choices))
    from nicegui_app.services.identity_links import store as store_links
    store_links(session, items, choices, command_id=command_id)
    mark_recheck_people(session, touched)
    session.flush()


def draft_command(parent, identity):
    return "identity-draft:" + hashlib.sha256((parent + "\0" + identity).encode()).hexdigest()[:40]


def store_drafts(workflow, session, prepared, *, parent_command):
    from nicegui_app.services.operation_context import current_operation_actor, bind_operation_actor
    receipts = []
    for original, plan in prepared:
        identity, version = original.schedule_id, original.version
        command_id = draft_command(parent_command, identity)
        record, replay = workflow._claim_operation_command(session, operation_type="dated_draft_edited", command_id=command_id,
            payload={"parentCommand": parent_command, "scheduleId": identity, "expectedVersion": version})
        if replay is not None:
            raise WorkflowConflictError("An attribution draft child already exists without its parent.")
        with bind_operation_actor(replace(current_operation_actor(), command_id=command_id)):
            workflow._store_dated_draft(session, identity, version, plan)
        receipt = {"scheduleId": identity, "version": version+1,
                   "documentDigest": hashlib.sha256(encode_draft(plan).encode()).hexdigest()}
        workflow._commit_operation_command(session, record=record, result=receipt, roster_week_id=None)
        workflow._audit(session, "dated_draft_edited", None, {"parentCommand": parent_command, **receipt})
        receipts.append({"commandId": command_id, **receipt})
    return receipts


def backup_children(workflow, session, receipt, parent):
    from nicegui_app.persistence.models import OperationCommandRecord
    children = list(publications.backup_commands(workflow, session, receipt, parent_command=parent))
    for item in receipt.get("drafts", []):
        command_id = draft_command(parent, item["scheduleId"])
        record = session.get(OperationCommandRecord, command_id)
        expected = {key: value for key, value in item.items() if key != "commandId"}
        fingerprint = workflow._operation_fingerprint("dated_draft_edited", {"parentCommand": parent,
            "scheduleId": item["scheduleId"], "expectedVersion": item["version"]-1})
        if (item["commandId"] != command_id or record is None or record.status != "committed"
                or record.operation_type != "dated_draft_edited" or record.request_fingerprint != fingerprint
                or workflow._decode_operation_receipt(record.result_json) != expected):
            raise WorkflowConflictError("The attribution draft receipt needs recovery review.")
        value = workflow._read_dated_draft(session, item["scheduleId"], item["version"])
        if hashlib.sha256(encode_draft(value.draft).encode()).hexdigest() != item["documentDigest"]:
            raise WorkflowConflictError("The attribution draft evidence changed.")
        children.append(command_id)
    return tuple(children)
