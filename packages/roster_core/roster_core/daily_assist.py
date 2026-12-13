"""Actual-date Assist planning provenance; never recurring ownership."""
from dataclasses import dataclass, replace
from datetime import date
import re

from roster_policy.configurable import parse_business_id
from roster_policy.configurable import BusinessId, SeatKey, SeatState
from .assist_seats import plan_rotation


@dataclass(frozen=True)
class AssistChoice:
    seat: SeatKey
    mode: str
    person_id: str | None = None
    status: str = "active"

    def __post_init__(self):
        if (not isinstance(self.seat, SeatKey) or self.seat.business is not BusinessId.ASSIST_IN_CHARGE
                or self.mode not in {"random", "fixed"} or self.status not in {"active", "superseded"}
                or (self.mode == "random" and self.person_id is not None)
                or (self.mode == "fixed" and (type(self.person_id) is not str or not 1 <= len(self.person_id) <= 64))
                or (self.status == "superseded" and self.mode != "fixed")):
            raise ValueError("Assist choices require an actual Assist date/seat, Random or Fixed, and a stable Fixed person ID.")

    def payload(self):
        return [[self.seat.duty_date.isoformat(), self.seat.business.value, self.seat.seat_index],
                self.mode, self.person_id, self.status]

    @classmethod
    def decode(cls, value):
        if type(value) is not list or len(value) != 4 or type(value[0]) is not list or len(value[0]) != 3:
            raise ValueError("Invalid Assist choice payload.")
        raw = value[0]
        return cls(SeatKey(date.fromisoformat(raw[0]), parse_business_id(raw[1]), raw[2]), *value[1:])


def canonical_choices(values):
    # Existing policies allow up to 20 display seats within one school year.
    # Include retained inactive keys without imposing a smaller Custom limit.
    if (type(values) is not tuple or len(values) > 20 * 366
            or any(not isinstance(value, AssistChoice) for value in values)
            or len({value.seat for value in values}) != len(values)):
        raise ValueError("Assist choices require unique actual-date seats.")
    return tuple(sorted(values, key=lambda value: value.seat.value))


def choice_payload(values):
    return [value.payload() for value in canonical_choices(values)]


def validate_choices(draft, *, require_assignments=False):
    if canonical_choices(draft.assist_choices) != draft.assist_choices:
        raise ValueError("Assist choices require canonical seat order.")
    if ((draft.assist_choices and (type(draft.generation_seed) is not str
                                 or re.fullmatch(r"[0-9a-f]{64}", draft.generation_seed) is None))
            or (not draft.assist_choices and draft.generation_seed is not None)):
        raise ValueError("Daily Assist choices require their recorded generation identity.")
    # Removed dates/seats remain provenance, not assignments on another date.
    required = {seat.key for row in draft.schedule.rows for seat in row.seats if seat.state is SeatState.REQUIRED}
    cells = {cell.key: cell for cell in draft.cells}
    for choice in draft.assist_choices:
        if (getattr(draft, 'effective_policies', ()) and choice.status == 'active'
                and choice.seat in required and choice.mode == 'random'
                and plan_rotation(draft, choice.seat.duty_date) is not None):
            raise ValueError('Random Assist choices cannot replace the effective Supervisor rotation.')
        if choice.status == "active" and choice.mode == "fixed" and choice.seat in required:
            cell = cells[choice.seat]
            if ((cell.state == "assigned" and cell.prefect_id != choice.person_id)
                    or (require_assignments and cell.state != "assigned")):
                raise ValueError("Fixed Assist selection conflicts with the assignment; explicitly change or supersede it.")


def active_choices(values, keys):
    required = set(keys)
    return {value.seat: value for value in values if value.status == "active" and value.seat in required}


def supersede_choices(values, changes):
    """An explicit assignee replacement keeps the old planning choice as history."""
    return tuple(replace(value, status="superseded")
                 if value.status == "active" and value.mode == "fixed" and value.seat in changes
                 and changes[value.seat] != value.person_id else value for value in values)
