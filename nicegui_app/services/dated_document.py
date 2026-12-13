"""One dated snapshot for private UI, PDF, PNG and a minimal public projection.

No candidate directory, fairness counters, leave reasons or approval evidence is
copied into the presentation. Public delivery still requires a separate share
authorization and current-version check; this module does not publish anything.
"""
from dataclasses import dataclass

from roster_core.schedule_draft import draft_kind, validate_draft
from roster_core.cp_draft import CpDraft
from roster_core.publication import PublicationId, PublicationRevision, validate_publication
from roster_policy import SchoolDay
from nicegui_app.services.dated_draft_types import DatedDraftSnapshot, draft_identity, draft_version
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.roster_presentation import (
    CalendarDay, RosterCellState, RosterRowSpec, RosterScheduleCell, RosterScheduleDay,
    RosterSchedulePresentation, RosterScheduleRow, display_business_name,
)


@dataclass(frozen=True)
class DatedRosterDocument:
    snapshot: DatedDraftSnapshot | PublicationRevision
    presentation: RosterSchedulePresentation

    def matches_revision(self, snapshot) -> bool:
        # A delivery authorization must reread the current source, not silently
        # issue a stale draft/download after publication, withdrawal or editing.
        return type(snapshot) is type(self.snapshot) and snapshot == self.snapshot

    def public_matrix(self) -> dict[str, object]:
        return self.presentation.to_public_dict(hidden_duties=internal_only_duties(self.snapshot.plan))


def internal_only_duties(plan):
    from roster_core.assist_seats import plan_policy
    return frozenset((day, post.business) for day in plan.schedule.dates
                     for post in plan_policy(plan, day).businesses if not post.public_visible)


def _row_spec(row) -> RosterRowSpec:
    label = display_business_name(row.business, row.business_name, custom_display=row.custom_display)
    if row.room is not None:
        label += f" - {row.room}"
    label += f" - {row.seat_index}"
    return RosterRowSpec(row.business, row.seat_index, label,
        (row.opening.start, row.opening.end), (row.service.start, row.service.end),
        room=row.room, business_name=row.business_name, custom_display=row.custom_display, base_room=row.base_room)


def service_display_fields(plan, key):
    """Optional presentation metadata resolved only from the captured plan."""
    from roster_core.assist_seats import plan_policy
    from roster_policy.configurable import row_for_seat
    row = row_for_seat(plan.schedule, key)
    post = next(post for post in plan_policy(plan, key.duty_date).businesses if post.business == key.business)
    return {**({"postLabel": row.business_name} if row.custom_display else {}),
            **({"postLabelZh": post.display_name_zh} if post.display_name_zh else {})}


def service_label_maps(plan):
    """Choice labels from the frozen source; dated assignments use exact fields."""
    policies = [reference.policy for _, reference in getattr(plan, 'effective_policies', ())] or [plan.schedule.policy]
    english = {row.business.value: row.business_name for row in plan.schedule.rows if row.custom_display}
    chinese = {post.business.value: post.display_name_zh for policy in policies
               for post in policy.businesses if post.display_name_zh}
    return {**({'postLabels': english} if english else {}), **({'postLabelsZh': chinese} if chinese else {})}


def ordered_roster_rows(plan):
    """One frozen visual order for readers, exports and rectangular editing."""
    policies = [reference.policy for _, reference in getattr(plan, 'effective_policies', ())] or [plan.schedule.policy]
    ordered = dict.fromkeys(post.business for policy in policies
                            for post in getattr(policy, 'display_businesses', policy.businesses))
    positions = {identity: index for index, identity in enumerate(ordered)}
    return tuple(sorted(plan.schedule.rows, key=lambda row: (positions[row.business], row.seat_index)))


def dated_document(snapshot: DatedDraftSnapshot | PublicationRevision) -> DatedRosterDocument:
    if isinstance(snapshot, PublicationRevision):
        validate_publication(snapshot)
        draft, identity, version, status = snapshot.plan, snapshot.identity.value, snapshot.version, snapshot.status
    elif isinstance(snapshot, DatedDraftSnapshot):
        draft_identity(snapshot.schedule_id)
        draft_version(snapshot.version)
        validate_draft(snapshot.draft)
        draft, identity, version, status = snapshot.draft, snapshot.schedule_id, snapshot.version, "draft"
    else:
        raise ValueError("A dated document requires an authorized immutable snapshot.")
    cells = {cell.key: cell for cell in draft.cells}
    day_type = CalendarDay if isinstance(draft, CpDraft) or draft.custom is not None else SchoolDay
    closed_days = set(draft.exceptions.closed_dates) | {cell.key.duty_date for cell in draft.cells if cell.state == 'day_closed'}
    days = tuple(RosterScheduleDay(day_type(day.weekday()), day,
        "day_closed" if day in closed_days else "open") for day in draft.schedule.dates)
    rows = []
    # Presentation order is frozen in the saved policy. Keep the compiler and
    # solver order intact so a layout change cannot select different people.
    for row in ordered_roster_rows(draft):
        spec = _row_spec(row)
        seats_by_date = {seat.key.duty_date: seat for seat in row.seats}
        displayed = []
        for day in days:
            seat = seats_by_date.get(day.duty_date)
            if seat is None:
                # A policy may add/remove capacity during the week. There is no
                # duty to edit or fill on dates where that position did not exist.
                displayed.append(RosterScheduleCell(day.day, row.business, row.seat_index,
                    RosterCellState.NOT_APPLICABLE, day.duty_date,
                    f"{day.duty_date.isoformat()}:{row.business.value}:{row.seat_index}"))
                continue
            cell = cells[seat.key]
            state = RosterCellState.ROOM_CLOSED if cell.state == "business_closed" else RosterCellState(cell.state)
            displayed.append(RosterScheduleCell(day_type(seat.key.duty_date.weekday()), row.business, row.seat_index,
                state, seat.key.duty_date, seat.key.value, prefect_id=cell.prefect_id, prefect_name=cell.prefect_name,
                editable=status == "draft" and state in {RosterCellState.ASSIGNED, RosterCellState.VACANT},
                occupancy_exception=any(grant.anchor.seat == cell.key for grant in draft.occupancy_exceptions),
                assignment_exception=any(grant.anchor.seat == cell.key for grant in draft.assignment_exceptions),
                context=_row_spec(seat.context) if seat.context is not None else None))
        rows.append(RosterScheduleRow(spec, tuple(displayed)))
    return DatedRosterDocument(snapshot, RosterSchedulePresentation(identity, draft.schedule.dates[0], version, status, days, tuple(rows),
        draft_kind(draft), draft.custom.title if draft.custom is not None else None, getattr(draft, "output_style", None)))


def capture_dated_document(source, identity: str | PublicationId, *, version: int | None = None) -> DatedRosterDocument:
    if isinstance(identity, PublicationId):
        snapshot = source.publication_snapshot(identity, version=version)
    else:
        draft_identity(identity)
        snapshot = source.dated_draft_snapshot(identity, version=version)
    return dated_document(snapshot)


def current_dated_snapshot(source, identity: str | PublicationId):
    """Read an authorized current source; never substitute another mode or draft."""
    if isinstance(identity, PublicationId):
        return source.publication_snapshot(identity)
    draft_identity(identity)
    snapshot = source.dated_draft_snapshot(identity)
    entries = source.dated_roster_summaries(mode=draft_kind(snapshot.draft), draft_id=identity)
    if (len(entries) != 1 or entries[0].route_id != identity
            or entries[0].draft_version != snapshot.version):
        raise WorkflowConflictError("The draft changed or was published; reload before downloading.")
    return snapshot


def capture_current_dated_document(source, identity: str | PublicationId) -> DatedRosterDocument:
    return dated_document(current_dated_snapshot(source, identity))
