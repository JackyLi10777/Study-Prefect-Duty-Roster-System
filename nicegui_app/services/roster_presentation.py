"""Shared, read-only presentation model for weekly roster surfaces.

Policy decides which slots exist and who may serve them.  This module only
normalizes those decisions so the browser preview, PDF renderer, and public
viewer cannot drift in their weekday/row/closed/vacant interpretation.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from enum import Enum, IntEnum
from typing import Iterable, Literal, Mapping
from roster_policy.configurable import BusinessId

from roster_policy import (
    DUTY_SERVICE_TIME_WINDOWS,
    ROOM_OPENING_TIME_WINDOWS,
    DutyPost,
    SchoolDay,
    is_chinese_display_name,
    is_room_open,
)


DAY_ORDER: tuple[SchoolDay, ...] = (
    SchoolDay.MONDAY,
    SchoolDay.TUESDAY,
    SchoolDay.WEDNESDAY,
    SchoolDay.THURSDAY,
    SchoolDay.FRIDAY,
)

class CalendarDay(IntEnum):
    MONDAY = 0
    TUESDAY = 1
    WEDNESDAY = 2
    THURSDAY = 3
    FRIDAY = 4
    SATURDAY = 5
    SUNDAY = 6


DAY_TEXT: dict[int, tuple[str, str]] = {
    SchoolDay.MONDAY: ("星期一", "MONDAY"),
    SchoolDay.TUESDAY: ("星期二", "TUESDAY"),
    SchoolDay.WEDNESDAY: ("星期三", "WEDNESDAY"),
    SchoolDay.THURSDAY: ("星期四", "THURSDAY"),
    SchoolDay.FRIDAY: ("星期五", "FRIDAY"),
    CalendarDay.SATURDAY: ("星期六", "SATURDAY"),
    CalendarDay.SUNDAY: ("星期日", "SUNDAY"),
}


ROSTER_TITLE = "Study Prefect Duty Roster"
DUTY_LOCATION_HEADING = "Duty / Location"

# Public names follow the official roster. Policy and snapshot spellings stay versioned.
SERVICE_NAMES = {
    BusinessId.ASSIST_IN_CHARGE: "Assist. in charge",
    BusinessId.STUDY_ROOM: "Study Room",
    BusinessId.HOMEWORK_COMPLETION: "Homework Completion room",
    BusinessId.FORM_1_STUDY_GROUP: "F1 Study Group",
    BusinessId.CP_FORM_1: "CP Test Revision - Form 1",
    BusinessId.CP_FORM_2: "CP Test Revision - Form 2",
    BusinessId.CP_FORM_3: "CP Test Revision - Form 3",
}

_SERVICE_ALIASES = {
    BusinessId.ASSIST_IN_CHARGE: {"助理首席"},
    BusinessId.STUDY_ROOM: {"自修室", "溫習室", "Study room", "Room 302 Study Room"},
    BusinessId.HOMEWORK_COMPLETION: {"功課班", "功課完成班", "Homework Completion", "Homework Completion Room", "Homework completion room"},
    BusinessId.FORM_1_STUDY_GROUP: {"中一溫習小組", "Form 1 Study Group"},
    BusinessId.CP_FORM_1: {"CP Test Revision · 中一", "CP Test Revision · Form 1"},
    BusinessId.CP_FORM_2: {"CP Test Revision · 中二", "CP Test Revision · Form 2"},
    BusinessId.CP_FORM_3: {"CP Test Revision · 中三", "CP Test Revision · Form 3"},
}


def display_business_name(business, original=None, *, custom_display=False):
    """Prefer the saved custom label and normalize known labels on standard seats."""
    if custom_display and original is not None:
        return original
    if business not in SERVICE_NAMES and original is None:
        raise ValueError('A custom service needs its saved display name.')
    if original is None or original in _SERVICE_ALIASES.get(business, ()):
        return SERVICE_NAMES[business]
    return original


def standard_weekly_label(post, label, *, custom_display):
    """Share the weekly default across the editor, current readers and exports."""
    if post == BusinessId.ASSIST_IN_CHARGE and not custom_display and label == "Assist. in charge":
        return "Duty Supervisor"
    return label


def draft_post_title(row, *, weekly):
    title = display_business_name(row.business, row.business_name, custom_display=row.custom_display)
    return standard_weekly_label(row.business, title, custom_display=row.custom_display) if weekly else title


def service_search_terms(business, original=None):
    """Former labels remain searchable without being displayed as service names."""
    return " ".join((display_business_name(business, original), *sorted(_SERVICE_ALIASES.get(business, ()))))


def roster_location_label(post, business_name, room, *, custom_display=False, weekly=False):
    """Keep real rooms and seat aliases in the version that supplied them."""
    if custom_display:
        title = display_business_name(post, business_name, custom_display=True)
        return f"{title} · {room}" if room is not None else title
    title = SERVICE_NAMES.get(post, business_name)
    if weekly:
        title = standard_weekly_label(post, title, custom_display=False)
    return f"Room {room} {title}" if room is not None else title


class RosterPresentationError(ValueError):
    """A malformed roster read model cannot be presented safely."""


class RosterCellState(str, Enum):
    """Stable semantic states shared by every roster surface."""

    ASSIGNED = "assigned"
    VACANT = "vacant"
    ROOM_CLOSED = "room_closed"
    DAY_CLOSED = "day_closed"
    UNAVAILABLE = "unavailable"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True)
class RosterRowSpec:
    post: DutyPost | BusinessId
    slot_index: int
    display_label: str
    opening_time_window: tuple[str, str] | None = None
    service_time_window: tuple[str, str] | None = None
    room: str | None = None
    business_name: str | None = None
    custom_display: bool = False
    base_room: str | None = None

    @property
    def label_zh(self) -> str:
        """Compatibility alias: duty-post names intentionally remain English."""

        return self.display_label

    @property
    def label_en(self) -> str:
        return self.display_label

    @property
    def opening_time(self) -> tuple[str, str]:
        """Room availability window retained as non-prominent metadata."""

        return self.opening_time_window or ROOM_OPENING_TIME_WINDOWS[self.post]

    @property
    def service_time(self) -> tuple[str, str]:
        """Actual prefect duty window shown in matrices and exports."""

        return self.service_time_window or DUTY_SERVICE_TIME_WINDOWS[self.post]


def _cell_context_dict(spec: RosterRowSpec) -> dict[str, object]:
    """Display-only dated context; policy references stay in the frozen source."""
    return {
        "labelZh": spec.label_zh, "labelEn": spec.label_en,
        "businessName": spec.business_name, "room": spec.room,
        "openingTime": _time_dict(spec.opening_time),
        "serviceTime": _time_dict(spec.service_time),
    }


ROSTER_ROWS: tuple[RosterRowSpec, ...] = (
    RosterRowSpec(DutyPost.ASSIST_IN_CHARGE, 1, "Assist. in charge"),
    RosterRowSpec(DutyPost.ROOM_302, 1, "Room 302 Study Room"),
    RosterRowSpec(DutyPost.ROOM_303, 1, "Homework Completion room - 1"),
    RosterRowSpec(DutyPost.ROOM_303, 2, "Homework Completion room - 2"),
    RosterRowSpec(DutyPost.ROOM_202, 1, "Room 202 F1 Study Group - 1"),
    RosterRowSpec(DutyPost.ROOM_202, 2, "Room 202 F1 Study Group - 2"),
)


def roster_row_spec(post: DutyPost, slot_index: int) -> RosterRowSpec:
    """Return the canonical presentation row for one policy post and slot."""

    for spec in ROSTER_ROWS:
        if spec.post == post and spec.slot_index == slot_index:
            return spec
    raise KeyError((post, slot_index))


def roster_display_label(post_code: str | DutyPost, slot_index: int = 1) -> str:
    """Resolve an assignment read model to its canonical duty-post label."""

    post = post_code if isinstance(post_code, DutyPost) else DutyPost[str(post_code)]
    return roster_row_spec(post, int(slot_index)).display_label


@dataclass(frozen=True)
class RosterScheduleDay:
    day: SchoolDay | CalendarDay
    duty_date: date | None
    state: Literal["open", "day_closed"] = "open"

    @property
    def label_zh(self) -> str:
        return DAY_TEXT[self.day][0]

    @property
    def label_en(self) -> str:
        return DAY_TEXT[self.day][1].title()


@dataclass(frozen=True)
class RosterScheduleCell:
    day: SchoolDay | CalendarDay
    post: DutyPost | BusinessId
    slot_index: int
    state: RosterCellState
    duty_date: date | None = None
    cell_key: str = ""
    assignment_id: int | None = None
    prefect_id: str | None = None
    prefect_name: str | None = None
    editable: bool = False
    occupancy_exception: bool = False
    assignment_exception: bool = False
    context: RosterRowSpec | None = None

    def __post_init__(self) -> None:
        if self.context is not None and (
            not isinstance(self.context, RosterRowSpec)
            or (self.context.post, self.context.slot_index) != (self.post, self.slot_index)
        ):
            raise RosterPresentationError("A dated cell context must retain its duty identity.")
        if self.state is RosterCellState.NOT_APPLICABLE and (
            self.assignment_id is not None or self.prefect_id is not None or self.prefect_name is not None
            or self.editable or self.occupancy_exception or self.assignment_exception
        ):
            raise RosterPresentationError("A non-applicable position cannot contain or edit an assignment.")

    @property
    def status(self) -> str:
        """Legacy browser/PDF status kept while callers migrate to ``state``."""

        if self.state is RosterCellState.ASSIGNED:
            return "active"
        if self.state is RosterCellState.VACANT:
            return "vacant"
        if self.state is RosterCellState.NOT_APPLICABLE:
            return "not_applicable"
        return "closed"


@dataclass(frozen=True)
class RosterScheduleRow:
    spec: RosterRowSpec
    cells: tuple[RosterScheduleCell, ...]


@dataclass(frozen=True)
class RosterSchedulePresentation:
    """Canonical weekly matrix with private and public-safe projections."""

    roster_week_id: int | str | None
    week_start: date
    version: int
    status: str
    days: tuple[RosterScheduleDay, ...]
    rows: tuple[RosterScheduleRow, ...]
    mode: Literal["weekly", "cp", "custom"] = "weekly"
    custom_title: str | None = None
    output_style: str | None = None

    @property
    def export_title(self) -> str:
        if self.custom_title is not None:
            return self.custom_title
        return "Sing Yin CP Test Revision Duty Roster" if self.mode == "cp" else ROSTER_TITLE

    def date_pages(self, limit: int = 10) -> tuple["RosterSchedulePresentation", ...]:
        """Slice real dates and matching cells together; never reconstruct a week."""
        if type(limit) is not int or not 1 <= limit <= 10:
            raise RosterPresentationError("Choose one to ten dates per page.")
        return tuple(replace(self, days=self.days[start:start + limit],
            rows=tuple(replace(row, cells=row.cells[start:start + limit]) for row in self.rows))
            for start in range(0, len(self.days), limit))

    def to_dict(self) -> dict[str, object]:
        """Serialize the full local presentation contract, including stable IDs."""

        return {
            "week": {
                "id": self.roster_week_id,
                "weekStart": self.week_start.isoformat(),
                "version": self.version,
                "status": self.status,
            },
            "days": [
                {
                    "code": item.day.name,
                    "date": item.duty_date.isoformat() if item.duty_date else None,
                    "labelZh": item.label_zh,
                    "labelEn": item.label_en,
                    "state": item.state,
                }
                for item in self.days
            ],
            "rows": [
                {
                    "postCode": row.spec.post.name,
                    "slotIndex": row.spec.slot_index,
                    "labelZh": row.spec.label_zh,
                    "labelEn": row.spec.label_en,
                    "openingTime": _time_dict(row.spec.opening_time),
                    "serviceTime": _time_dict(row.spec.service_time),
                    "cells": [
                        {
                            "dayCode": cell.day.name,
                            "date": cell.duty_date.isoformat() if cell.duty_date else None,
                            "cellKey": cell.cell_key,
                            "state": cell.state.value,
                            "assignmentId": cell.assignment_id,
                            "prefectId": cell.prefect_id,
                            "prefectName": cell.prefect_name,
                            "editable": cell.editable,
                            **({"occupancyException": True} if cell.occupancy_exception else {}),
                            **({"assignmentException": True} if cell.assignment_exception else {}),
                            **({"context": _cell_context_dict(cell.context)} if cell.context is not None else {}),
                        }
                        for cell in row.cells
                    ],
                }
                for row in self.rows
            ],
        }

    def for_sharing(self, hidden_duties):
        """Use the same dated visibility rule for a group image and a public view."""
        if not hidden_duties:
            return self
        visible = []
        for row in self.rows:
            if not any((cell.duty_date, cell.post) in hidden_duties for cell in row.cells):
                visible.append(row)
                continue
            cells = tuple(
                RosterScheduleCell(cell.day, cell.post, cell.slot_index, RosterCellState.NOT_APPLICABLE, cell.duty_date)
                if (cell.duty_date, cell.post) in hidden_duties else cell for cell in row.cells)
            first = next((cell for cell in cells if cell.state is not RosterCellState.NOT_APPLICABLE), None)
            if first is not None:
                visible.append(RosterScheduleRow(first.context or row.spec, cells))
        return replace(self, rows=tuple(visible))

    def to_public_dict(self, *, hidden_duties=frozenset()) -> dict[str, object]:
        """Return the existing minimum-data public-viewer matrix schema."""

        if self.mode != "weekly":
            raise RosterPresentationError("CP and custom rosters do not use the regular public viewer.")

        rows: list[dict[str, object]] = []
        for row in self.for_sharing(hidden_duties).rows:
            spec = row.spec
            public_cells: list[dict[str, object]] = []
            for cell in row.cells:
                if cell.state is RosterCellState.ASSIGNED:
                    name_zh = str(cell.prefect_name or "").strip()
                    if not is_chinese_display_name(name_zh):
                        raise RosterPresentationError(
                            "Every name in a public roster must be a valid Chinese display name."
                        )
                    public_cells.append(
                        {
                            "status": "assigned",
                            "state": RosterCellState.ASSIGNED.value,
                            "nameZh": name_zh,
                            **({"occupancyException": True} if cell.occupancy_exception else {}),
                            **({"assignmentException": True} if cell.assignment_exception else {}),
                        }
                    )
                elif cell.state is RosterCellState.VACANT:
                    public_cells.append(
                        {"status": "vacant", "state": RosterCellState.VACANT.value}
                    )
                elif cell.state is RosterCellState.NOT_APPLICABLE:
                    public_cells.append({"status": "not_applicable", "state": cell.state.value})
                else:
                    # Keep the v1 ``status`` value for deployed viewers while
                    # exposing the additive semantic state required to
                    # distinguish a room-policy closure from a whole-day
                    # weekly override.
                    public_cells.append(
                        {"status": "closed", "state": cell.state.value}
                    )
                if cell.context is not None:
                    public_cells[-1]["context"] = _cell_context_dict(cell.context)
            rows.append(
                {
                    "postCode": spec.post.name,
                    "slotIndex": spec.slot_index,
                    "labelZh": spec.label_zh,
                    "labelEn": spec.label_en,
                    "dutyTime": _time_dict(spec.service_time),
                    "cells": public_cells,
                }
            )
        return {
            "weekStart": self.week_start.isoformat(),
            "version": self.version,
            "days": [
                {
                    "code": item.day.name,
                    "date": item.duty_date.isoformat() if item.duty_date else None,
                    "labelZh": item.label_zh,
                    "labelEn": item.label_en,
                    "state": item.state,
                }
                for item in self.days
            ],
            "rows": rows,
        }


def build_roster_presentation(
    week: Mapping[str, object],
    assignments: Iterable[Mapping[str, object]],
    *,
    closed_days: Iterable[str | SchoolDay] = (),
    unavailable_slots: Iterable[object] = (),
    editable: bool | None = None,
    strict: bool = False,
) -> RosterSchedulePresentation:
    """Build the canonical dated matrix from an atomic workflow snapshot."""

    week_start = _coerce_week_start(week.get("weekStart"))
    status = str(week.get("status") or "draft")
    if editable is None:
        editable = status == "draft"
    resolved_closed_days = _closed_days(week.get("closedDays"), closed_days, strict=strict)
    resolved_unavailable_slots = _unavailable_slots(
        week.get("slotExceptions", week.get("unavailableSlots")),
        unavailable_slots,
        strict=strict,
    )
    rows = _build_rows(
        assignments,
        week_start=week_start,
        closed_days=resolved_closed_days,
        unavailable_slots=resolved_unavailable_slots,
        editable=bool(editable),
        strict=strict,
    )
    return RosterSchedulePresentation(
        roster_week_id=_optional_int(week.get("id")),
        week_start=week_start,
        version=_optional_int(week.get("version")) or 1,
        status=status,
        days=tuple(
            RosterScheduleDay(
                day,
                week_start + timedelta(days=int(day)),
                "day_closed" if day in resolved_closed_days else "open",
            )
            for day in DAY_ORDER
        ),
        rows=rows,
    )


def build_roster_schedule(
    assignments: Iterable[Mapping[str, object]],
    *,
    closed_days: Iterable[str | SchoolDay] = (),
    unavailable_slots: Iterable[object] = (),
) -> tuple[RosterScheduleRow, ...]:
    """Compatibility adapter returning the historical undated row tuple."""

    return _build_rows(
        assignments,
        week_start=None,
        closed_days=_closed_days(None, closed_days, strict=False),
        unavailable_slots=_unavailable_slots(None, unavailable_slots, strict=False),
        editable=True,
        strict=False,
    )


def _build_rows(
    assignments: Iterable[Mapping[str, object]],
    *,
    week_start: date | None,
    closed_days: frozenset[SchoolDay],
    unavailable_slots: frozenset[tuple[SchoolDay, DutyPost, int]],
    editable: bool,
    strict: bool,
) -> tuple[RosterScheduleRow, ...]:
    indexed: dict[tuple[str, str, int], Mapping[str, object]] = {}
    valid_keys = {
        (day.name, spec.post.name, spec.slot_index)
        for day in DAY_ORDER for spec in ROSTER_ROWS
    }
    for item in assignments:
        try:
            if strict and type(item["slotIndex"]) is not int:
                raise ValueError("A slot index must be an integer.")
            key = (str(item["day"]), str(item["postCode"]), int(item["slotIndex"]))
            if strict and key not in valid_keys:
                raise ValueError("The assignment is outside the five-day, six-post matrix.")
        except (KeyError, TypeError, ValueError) as error:
            if strict:
                raise RosterPresentationError("The roster contains an invalid assignment.") from error
            continue
        existing = indexed.get(key)
        if existing is not None:
            existing_status = str(existing.get("status") or "")
            item_status = str(item.get("status") or "")
            if existing_status == "active" and item_status == "replaced":
                continue
            if existing_status == "replaced" and item_status == "active":
                indexed[key] = item
                continue
            if strict:
                raise RosterPresentationError("The roster contains a duplicate duty slot.")
        indexed[key] = item

    rows: list[RosterScheduleRow] = []
    for spec in ROSTER_ROWS:
        cells: list[RosterScheduleCell] = []
        for day in DAY_ORDER:
            duty_date = week_start + timedelta(days=int(day)) if week_start else None
            common = {
                "day": day,
                "post": spec.post,
                "slot_index": spec.slot_index,
                "duty_date": duty_date,
                "cell_key": f"{day.name}:{spec.post.name}:{spec.slot_index}",
            }
            if day in closed_days:
                cells.append(
                    RosterScheduleCell(**common, state=RosterCellState.DAY_CLOSED, editable=False)
                )
                continue
            if not is_room_open(spec.post, day):
                cells.append(
                    RosterScheduleCell(**common, state=RosterCellState.ROOM_CLOSED, editable=False)
                )
                continue
            if (day, spec.post, spec.slot_index) in unavailable_slots:
                cells.append(
                    RosterScheduleCell(**common, state=RosterCellState.UNAVAILABLE, editable=False)
                )
                continue
            item = indexed.get((day.name, spec.post.name, spec.slot_index))
            if item is None:
                if strict:
                    raise RosterPresentationError("The roster is missing a required duty slot.")
                cells.append(
                    RosterScheduleCell(**common, state=RosterCellState.VACANT, editable=editable)
                )
                continue
            assignment_status = str(item.get("status") or "")
            assignment_id = _optional_int(item.get("id"))
            prefect_id = str(item.get("prefectId") or "").strip() or None
            if assignment_status == "vacant":
                cells.append(
                    RosterScheduleCell(
                        **common,
                        state=RosterCellState.VACANT,
                        assignment_id=assignment_id,
                        editable=editable,
                    )
                )
                continue
            if assignment_status not in {"active", "replaced"}:
                if strict:
                    raise RosterPresentationError("The roster contains an invalid assignment status.")
                cells.append(
                    RosterScheduleCell(
                        **common,
                        state=RosterCellState.VACANT,
                        assignment_id=assignment_id,
                        editable=editable,
                    )
                )
                continue
            prefect_name = str(item.get("prefectName") or "").strip() or None
            if strict and not prefect_name:
                raise RosterPresentationError("The roster contains an assignment without a prefect name.")
            cells.append(
                RosterScheduleCell(
                    **common,
                    state=RosterCellState.ASSIGNED,
                    assignment_id=assignment_id,
                    prefect_id=prefect_id,
                    prefect_name=prefect_name,
                    editable=editable,
                )
            )
        frozen_spec = replace(
            spec, opening_time_window=spec.opening_time, service_time_window=spec.service_time
        )
        rows.append(RosterScheduleRow(frozen_spec, tuple(cells)))
    return tuple(rows)


def _unavailable_slots(
    week_value: object,
    explicit: Iterable[object],
    *,
    strict: bool,
) -> frozenset[tuple[SchoolDay, DutyPost, int]]:
    values: list[object] = []
    if week_value is not None:
        if isinstance(week_value, (str, Mapping)):
            values.append(week_value)
        else:
            try:
                values.extend(iter(week_value))  # type: ignore[arg-type]
            except TypeError as error:
                if strict:
                    raise RosterPresentationError("The roster contains an invalid unavailable-slot list.") from error
    values.extend(explicit)
    result: set[tuple[SchoolDay, DutyPost, int]] = set()
    valid_keys = {
        (day, spec.post, spec.slot_index)
        for day in DAY_ORDER
        for spec in ROSTER_ROWS
        if is_room_open(spec.post, day)
    }
    for value in values:
        try:
            if isinstance(value, Mapping):
                if value.get("kind", "unavailable") != "unavailable":
                    raise ValueError
                raw_key = value.get("cellKey")
                if raw_key:
                    day_code, post_code, slot_text = str(raw_key).split(":", 2)
                    slot = (SchoolDay[day_code], DutyPost[post_code], int(slot_text))
                else:
                    slot = (
                        SchoolDay[str(value["day"])],
                        DutyPost[str(value["postCode"])],
                        int(value["slotIndex"]),
                    )
            elif isinstance(value, tuple) and len(value) == 3:
                raw_day, raw_post, raw_index = value
                slot = (
                    raw_day if isinstance(raw_day, SchoolDay) else SchoolDay[str(raw_day)],
                    raw_post if isinstance(raw_post, DutyPost) else DutyPost[str(raw_post)],
                    int(raw_index),
                )
            else:
                day_code, post_code, slot_text = str(value).split(":", 2)
                slot = (SchoolDay[day_code], DutyPost[post_code], int(slot_text))
            if slot not in valid_keys:
                raise ValueError
            result.add(slot)
        except (KeyError, TypeError, ValueError):
            if strict:
                raise RosterPresentationError("The roster contains an invalid unavailable slot.") from None
    return frozenset(result)


def _closed_days(
    week_value: object,
    explicit: Iterable[str | SchoolDay],
    *,
    strict: bool,
) -> frozenset[SchoolDay]:
    values: list[object] = []
    if week_value is not None:
        if isinstance(week_value, (str, SchoolDay)):
            values.append(week_value)
        else:
            try:
                values.extend(iter(week_value))  # type: ignore[arg-type]
            except TypeError as error:
                if strict:
                    raise RosterPresentationError("The roster contains an invalid closed-day list.") from error
    values.extend(explicit)
    result: set[SchoolDay] = set()
    for value in values:
        try:
            result.add(value if isinstance(value, SchoolDay) else SchoolDay[str(value)])
        except (KeyError, TypeError):
            if strict:
                raise RosterPresentationError("The roster contains an invalid closed day.") from None
    return frozenset(result)


def _coerce_week_start(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as error:
            raise RosterPresentationError("Roster week start must be an ISO calendar date.") from error
    raise RosterPresentationError("Roster week start must be a date or ISO date string.")


def _optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _time_dict(value: tuple[str, str]) -> dict[str, str]:
    return {"start": value[0], "end": value[1]}


__all__ = [
    "DAY_ORDER",
    "DAY_TEXT",
    "ROSTER_ROWS",
    "RosterCellState",
    "RosterPresentationError",
    "RosterRowSpec",
    "RosterScheduleCell",
    "RosterScheduleDay",
    "RosterSchedulePresentation",
    "RosterScheduleRow",
    "build_roster_presentation",
    "build_roster_schedule",
    "roster_display_label",
    "roster_row_spec",
]
