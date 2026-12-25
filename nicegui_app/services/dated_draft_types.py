"""Backend-only dated draft identities; never aliases for old integer weeks."""
from dataclasses import dataclass
from datetime import date
import re
from typing import Literal

from roster_core.dated_draft import WeeklyDraft
from roster_core.dated_draft import canonical_locks
from roster_core.cp_draft import CpDraft
from roster_policy.configurable import ScheduleExceptions, SeatKey
from nicegui_app.services.workflow_types import WorkflowError


def exception_payload(exceptions):
    if not isinstance(exceptions, ScheduleExceptions):
        raise WorkflowError("Explicit dated schedule exceptions are required.")
    if exceptions.reopened:
        raise WorkflowError("Published seat reopenings cannot be copied to a draft.")
    return {"closed": [value.isoformat() for value in exceptions.closed_dates],
            "unavailable": [[entry.seat.value, entry.approval_reference] for entry in exceptions.unavailable]}


def edit_payload(changes):
    if not isinstance(changes, dict) or any(not isinstance(key, SeatKey) or (value is not None and type(value) is not str)
                                            for key, value in changes.items()):
        raise WorkflowError("Edits require actual-date seat keys and person IDs or explicit vacancy.")
    return sorted([[key.value, value] for key, value in changes.items()])


def lock_payload(locks):
    return [key.value for key in canonical_locks(locks)]


def draft_date_dependencies(draft):
    """Reasons to retain an actual date from an existing CP or custom draft."""
    from collections import defaultdict

    dates = defaultdict(set)
    for key in draft.locks:
        dates[key.duty_date].add("locked")
    for day in draft.exceptions.closed_dates:
        dates[day].add("closure")
    for entry in draft.exceptions.unavailable:
        dates[entry.seat.duty_date].add("approval")
    for entry in (*draft.occupancy_exceptions, *draft.assignment_exceptions):
        dates[entry.anchor.seat.duty_date].add("approval")
    for entry in getattr(draft, "weekday_consents", ()):
        dates[entry.seat.duty_date].add("approval")
    for _, day in draft.leaves:
        dates[day].add("leave")
    return dict(dates)


def require_draft_dates(draft, proposed):
    removed = sorted(draft_date_dependencies(draft).keys() - set(proposed))
    if removed:
        raise WorkflowError("Resolve locked seats, closures, approvals or unavailability before removing dates: "
                            + ", ".join(day.isoformat() for day in removed))


def draft_identity(value: str) -> str:
    if type(value) is not str or re.fullmatch(r"DRAFT-[0-9a-f]{32}", value) is None:
        raise WorkflowError("Select an existing dated draft identity.")
    return value


def draft_version(value: int) -> int:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise WorkflowError("Select an explicit positive draft version.")
    return value


def reject_dated_draft(value) -> None:
    from roster_core.publication import PublicationId
    if isinstance(value, PublicationId) or (isinstance(value, str) and value.startswith("ROSTER-")):
        raise WorkflowError("Dated publications cannot use legacy publication, adjustment, sharing or export.")
    if isinstance(value, str) and value.startswith("DRAFT-"):
        raise WorkflowError("Dated drafts cannot use legacy publication, adjustment, sharing or export.")


@dataclass(frozen=True)
class DatedDraftSnapshot:
    schedule_id: str
    version: int
    draft: WeeklyDraft | CpDraft


@dataclass(frozen=True)
class DatedRosterSummary:
    draft_id: str
    week_start: date
    draft_version: int
    publication_id: str | None = None
    publication_version: int | None = None
    publication_status: str | None = None
    rebuilt: bool = False
    mode: str = "weekly"
    title: str | None = None

    @property
    def route_id(self) -> str:
        return self.draft_id if self.rebuilt or self.publication_id is None else self.publication_id

    @property
    def status(self) -> str:
        return "draft" if self.rebuilt else self.publication_status or "draft"

    def dashboard_week(self):
        return {"id": self.route_id, "weekStart": self.week_start, "status": self.status,
                "version": self.draft_version if self.status == "draft" else self.publication_version}


def summary_page(page, week_start, mode="weekly"):
    if mode not in {"weekly", "cp", "custom"}:
        raise WorkflowError("Choose regular, CP or custom rosters.")
    if type(page) is not int or not 1 <= page <= 10000:
        raise WorkflowError("Select a valid history page.")
    if week_start is not None and (type(week_start) is not date or (mode == "weekly" and week_start.weekday() != 0)):
        raise WorkflowError("Select an actual date (Monday for ordinary rosters).")
    return (page - 1) * 20


@dataclass(frozen=True)
class DatedDraftCommandResult:
    command_id: str
    snapshot: DatedDraftSnapshot
    backup_status: Literal["verified", "pending", "not_applicable", "not_required"]
    replayed: bool = False
    backup_policy_version: int | None = None
