"""Typed publication workflow results and explicit approval-recording inputs."""
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal

from roster_core.candidate_review import CandidateReview
from roster_core.publication import ApprovalEvidence, PublicationError, PublicationId, PublicationRevision, ordinary_contributions
from roster_core.publication import effective_occupancy
from roster_core.dated_draft import DutyCommitment, _excluded_dates
from roster_policy import SchoolDay
from roster_policy.configurable import SeatKey


@dataclass(frozen=True)
class ApprovalAttestation:
    seat: SeatKey
    reference: str
    reason: str
    source: str

    def __post_init__(self):
        if type(self.reason) is str and not self.reason.strip():
            object.__setattr__(self, "reason", "")


@dataclass(frozen=True, kw_only=True)
class OpenSeatReview(CandidateReview):
    notify_team_if_vacant: bool
    notify_head: bool


@dataclass(frozen=True)
class PublicationCommandResult:
    command_id: str
    snapshot: PublicationRevision
    backup_status: Literal["verified", "pending", "not_applicable", "not_required"]
    replayed: bool = False
    backup_policy_version: int | None = None


def publication_identity(value):
    if not isinstance(value, PublicationId):
        raise PublicationError("Use the typed publication identity returned by its workflow.")
    return value.value


def approval_payload(values):
    if type(values) is not tuple or any(not isinstance(item, ApprovalAttestation) or not isinstance(item.seat, SeatKey) for item in values):
        raise PublicationError("Approval requires explicit typed attestations.")
    return sorted([[item.seat.value, item.reference, item.reason, item.source] for item in values])


def record_approvals(values, *, actor_mode, actor_subject, command_id):
    approval_payload(values)
    return tuple(ApprovalEvidence(item.seat, item.reference, item.reason, item.source, actor_mode, actor_subject, command_id)
                 for item in values)


def people_with_publication_fairness(people, current, *, session=None):
    """Keep existing legacy/manual anchors separate; add derived facts once."""
    from nicegui_app.services.ordinary_history import ordinary_publication_totals
    return people_with_totals(people, ordinary_publication_totals(current, session=session))


def people_with_totals(people, contributions):
    return tuple(replace(person, history_weight=person.history_weight + contributions[person.id][0],
                          history_duties=person.history_duties + contributions[person.id][1])
                 if person.id in contributions else person for person in people)


def rows_with_publication_fairness(rows, current, *, session=None):
    """Project audit totals without changing stored/manual anchors or caller rows."""
    from nicegui_app.services.ordinary_history import ordinary_publication_totals
    contributions = ordinary_publication_totals(current, session=session)
    result = []
    for row in rows:
        value = dict(row)
        contribution = contributions.get(value["id"])
        if contribution is not None:
            value["historyWeight"] += contribution[0]
            value["historyDuties"] += contribution[1]
        result.append(value)
    return sorted(result, key=lambda row: (row["historyWeight"], row["nameZh"]))


def leave_days_with_publications(leaves, monday, current):
    """Keep legacy writers from bypassing the new published commitments."""
    result = {identity: set(days) for identity, days in leaves.items()}
    dates = tuple(monday + timedelta(days=day) for day in range(5))
    occupied = tuple(DutyCommitment.from_occupied(item) for item in effective_occupancy(current))
    for identity, day in _excluded_dates((), occupied, dates):
        result.setdefault(identity, set()).add(SchoolDay(day.weekday()))
    return result
