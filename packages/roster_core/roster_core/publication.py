"""Immutable ordinary/CP publication decisions shared by storage adapters.

Storage owns actor authorization, expected-version claims, live input capture and
the atomic current pointer. This Module owns the complete proposed result; no
renderer or report is allowed to mutate it or consult today's policy instead.
"""
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
import hashlib
import json
import re
import zlib

from roster_policy.configurable import parse_business_id
from roster_policy.configurable import BusinessId, ScheduleMode, SeatKey, row_for_seat, rows_by_seat
from .command_identity import normalize_command_id
from .dated_draft import DraftError, RetainedWeekday, WeeklyDraft, exception_layout
from .ordinary_fairness import ordinary_duty_weight
from .assist_seats import plan_policy
from .cp_draft import CpDraft, revise_cp_exceptions
from .weekday_consent import WeekdayConsent
from . import occupancy_exception as occupancy_rules
from .publication_draft_returns import (
    DraftReturnTransfer, validate_transfers, transfer_grants, preserves_initial_cells, matches_draft_grant,
)
from .schedule_draft import decode_draft_with_canonical, edit_draft, encode_draft, validate_draft


class PublicationError(ValueError):
    """A request or stored publication violates its immutable contract."""


def _text(value, label, limit=512, *, allow_empty=False):
    if type(value) is not str or value != value.strip() or len(value) > limit or (not allow_empty and not value):
        requirement = "bounded text" if allow_empty else "bounded nonblank text"
        raise PublicationError(f"{label} requires {requirement}.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise PublicationError(f"{label} requires valid Unicode.") from error
    return value


def _version(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise PublicationError("A version must be a positive signed 64-bit integer.")
    return value


@dataclass(frozen=True)
class PublicationId:
    value: str

    def __post_init__(self):
        if type(self.value) is not str or re.fullmatch(r"ROSTER-[0-9a-f]{32}", self.value) is None:
            raise PublicationError("Select an existing typed publication identity.")


@dataclass(frozen=True)
class DraftSource:
    identity: str
    version: int
    digest: str

    def __post_init__(self):
        if type(self.identity) is not str or re.fullmatch(r"DRAFT-[0-9a-f]{32}", self.identity) is None:
            raise PublicationError("Publication requires an actual draft identity.")
        _version(self.version)
        if type(self.digest) is not str or re.fullmatch(r"[0-9a-f]{64}", self.digest) is None:
            raise PublicationError("Publication requires its reviewed draft digest.")

    @classmethod
    def capture(cls, identity, version, draft):
        return cls._from_canonical(identity, version, encode_draft(draft))

    @classmethod
    def _from_canonical(cls, identity, version, document):
        return cls(identity, version, hashlib.sha256(document.encode("utf-8")).hexdigest())


@dataclass(frozen=True)
class ApprovalEvidence:
    """Internal proof recorded by an authorized workflow, never a public field."""
    seat: SeatKey
    reference: str
    reason: str
    source: str
    actor_mode: str
    actor_subject: str
    command_id: str

    def __post_init__(self):
        if not isinstance(self.seat, SeatKey):
            raise PublicationError("Approval requires an actual-date seat.")
        _text(self.reason, "Approval reason", allow_empty=self.actor_mode == "team_head")
        for label, value in (("Approval reference", self.reference),
                             ("Approval source", self.source), ("Approval actor", self.actor_subject)):
            _text(value, label)
        if self.actor_mode not in {"admin", "local_maintenance", "guest_practice", "team_head", "system_administrator"}:
            raise PublicationError("Approval requires a verified roster publication authority.")
        if normalize_command_id(self.command_id) != self.command_id:
            raise PublicationError("Approval command must be canonical.")


@dataclass(frozen=True)
class RebuildSource:
    withdrawn_version: int
    first_draft_version: int
    command_id: str

    def __post_init__(self):
        _version(self.withdrawn_version)
        _version(self.first_draft_version)
        if normalize_command_id(self.command_id) != self.command_id:
            raise PublicationError("Rebuild command must be canonical.")


@dataclass(frozen=True)
class PublicationRevision:
    identity: PublicationId
    version: int
    source: DraftSource
    plan: WeeklyDraft | CpDraft
    status: str
    operation: str
    command_id: str
    reason: str
    approvals: tuple[ApprovalEvidence, ...] = ()
    restored_from: tuple[int, SeatKey] | None = None
    rebuilt_from: RebuildSource | None = None
    draft_returns: tuple[DraftReturnTransfer, ...] = ()


@dataclass(frozen=True)
class OccupiedSeat:
    person_id: str
    duty_date: date
    mode: ScheduleMode
    schedule_id: PublicationId
    version: int
    seat: SeatKey
    start_minute: int
    end_minute: int
    team_id: str = "study_prefects"

    @property
    def interval(self):
        from .occupancy import AssignmentInterval
        return AssignmentInterval("service_weave", self.schedule_id.value + "/" + self.seat.value,
            self.version, self.team_id, self.person_id, self.duty_date, self.start_minute, self.end_minute)


@dataclass(frozen=True)
class OrdinaryContribution:
    person_id: str
    points: float
    duty_count: int
    sources: tuple[OccupiedSeat, ...]


def _continuing_markers(plan):
    return {(person.id, item.duty_date) for person in plan.people
        for item in person.dated_availability or () if item.continuing}


def continuing_duty_fact(value, cell):
    """Stable person, seat, service time and room, independent of display names."""
    row = row_for_seat(value.plan.schedule, cell.key)
    return occupancy_rules.fact_for(value.plan, value.identity.value, cell), row.room


def _validate_questionnaire_continuity(previous, current):
    markers = _continuing_markers(current.plan)
    if not markers:
        return
    if (previous is None or previous.status != "published" or current.identity != previous.identity
            or current.version != previous.version + 1 or current.operation in {"published", "republished"}):
        raise PublicationError("Duty continuation requires the immediately preceding published version.")
    before = {cell.key: cell for cell in previous.plan.cells if cell.state == "assigned"}
    for cell in current.plan.cells:
        if cell.state != "assigned" or (cell.prefect_id, cell.key.duty_date) not in markers:
            continue
        original = before.get(cell.key)
        if original is None or continuing_duty_fact(previous, original) != continuing_duty_fact(current, cell):
            raise PublicationError("Duty continuation cannot move, restore or change an assignment's person, service or room.")


def continuing_questionnaire_people(current, changes, people):
    """A current publication can keep its exact duties without new eligibility.

    The marker remains unavailable to candidates/generators. Assigned-cell
    validation can read only the underlying availability captured by the live
    resolver, so actual membership, dated restrictions, leave and occupancy
    retain their ordinary enforcement.
    """
    from .effective_availability import blocks_new_assignment
    validate_publication(current)
    if current.status != "published" or type(changes) is not dict:
        raise PublicationError("Continuing assignments require a current published plan and explicit changes.")
    before = {cell.key: cell for cell in current.plan.cells}
    people = tuple(people)
    by_person = {person.id: person for person in people}
    for key, identity in changes.items():
        old = before.get(key)
        if old is None:
            raise PublicationError("Choose an existing published seat.")
        if identity is not None and identity != old.prefect_id and identity in by_person:
            if blocks_new_assignment(by_person[identity], key.duty_date):
                raise PublicationError("This person is not eligible for a new or restored assignment.")
    continuing = {(cell.prefect_id, cell.key.duty_date) for cell in current.plan.cells
        if cell.state == "assigned" and changes.get(cell.key, cell.prefect_id) == cell.prefect_id}
    result = []
    for person in people:
        if person.dated_availability is None:
            result.append(person)
            continue
        facts = tuple(item.for_publication((person.id, item.duty_date) in continuing)
                      for item in person.dated_availability)
        result.append(replace(person, dated_availability=facts))
    return tuple(result)


def validate_publication(value):
    if not isinstance(value, PublicationRevision):
        raise PublicationError("An immutable publication requires typed identity and source.")
    try:
        validate_draft(value.plan)
    except (ValueError, TypeError, AttributeError) as error:
        raise PublicationError("The publication snapshot violates its frozen rules.") from error
    _validate_publication_fields(value)


def _validate_publication_fields(value):
    # Both the direct caller and the canonical draft decoder check the plan first.
    try:
        if not isinstance(value.identity, PublicationId) or not isinstance(value.source, DraftSource):
            raise PublicationError("An immutable publication requires typed identity and source.")
        _version(value.version)
        if value.identity.value != "ROSTER-" + value.source.identity[6:]:
            raise PublicationError("Publication does not belong to its originating draft lineage.")
        if value.plan.exceptions.reopened and value.operation in {"published", "republished"}:
            raise PublicationError("Only a later seat correction may reopen a published seat.")
        markers = _continuing_markers(value.plan)
        assigned_dates = {(cell.prefect_id, cell.key.duty_date) for cell in value.plan.cells if cell.state == "assigned"}
        if markers and (value.operation in {"published", "republished"} or not markers <= assigned_dates):
            raise PublicationError("Duty continuation is restricted to continuing published assignments.")
        if isinstance(value.plan, WeeklyDraft):
            from .daily_assist import validate_choices
            validate_choices(value.plan, require_assignments=True)
        if any(item.anchor.schedule_id != value.identity.value or item.source_version >= value.version
               for item in value.plan.occupancy_exceptions + value.plan.assignment_exceptions):
            raise PublicationError("Occupancy exception anchors belong to this exact publication.")
        grants = value.plan.occupancy_exceptions + value.plan.assignment_exceptions
        if value.operation == "republished" and grants:
            raise PublicationError("Republication cannot carry administrative assignment exceptions.")
        if value.operation == "published" and grants and (value.draft_returns or any(
                grant.source_version != 0 or grant.command_id != value.command_id for grant in grants)):
            raise PublicationError("A first-publication exception must originate in its own publication command without consented transfers.")
        validate_transfers(value.source, value.plan, value.draft_returns)
        for item in getattr(value.plan, "retained_weekdays", ()):
            if (item.schedule_id != value.identity.value or item.source_version >= value.version
                    or value.operation in {"published", "republished"}):
                raise PublicationError("Retained weekdays belong only to a continuing existing publication assignment.")
        for item in getattr(value.plan, "weekday_consents", ()):
            if item.source_kind == "draft":
                if item.schedule_id != value.identity.value or not matches_draft_grant(item, value.draft_returns):
                    raise PublicationError("Draft weekday consent requires its exact initial transfer evidence.")
                continue
            if (item.schedule_id != value.identity.value or item.source_version >= value.version
                    or value.operation in {"published", "republished"}):
                raise PublicationError("Weekday consent belongs only to this exchanged assignment lineage.")
        if normalize_command_id(value.command_id) != value.command_id:
            raise PublicationError("Publication command must be canonical.")
        _text(value.reason, "Publication reason")
        if value.operation not in {"published", "republished", "corrected", "restored", "withdrawn"}:
            raise PublicationError("Unknown publication operation.")
        if value.status != ("withdrawn" if value.operation == "withdrawn" else "published"):
            raise PublicationError("Publication status and operation disagree.")
        if (value.version == 1) != (value.operation == "published"):
            raise PublicationError("Initial publication and subsequent versions have distinct operations.")
        if value.operation in {"published", "republished"} and any(cell.state == "vacant" for cell in value.plan.cells):
            raise PublicationError("Fill every required seat or explicitly record approved unavailability before publishing.")
        unavailable = {entry.seat: entry.approval_reference for entry in value.plan.exceptions.unavailable}
        if type(value.approvals) is not tuple or any(not isinstance(item, ApprovalEvidence) for item in value.approvals):
            raise PublicationError("Approval proofs must be immutable and typed.")
        if (len(value.approvals) != len(unavailable)
                or {item.seat: item.reference for item in value.approvals} != unavailable
                or tuple(sorted(value.approvals, key=lambda item: item.seat.value)) != value.approvals):
            raise PublicationError("Only explicitly unavailable seats require matching recorded approvals.")
        if value.operation in {"published", "republished"} and any(item.command_id != value.command_id for item in value.approvals):
            raise PublicationError("An approval must be recorded by this publication command.")
        if value.rebuilt_from is not None:
            if (not isinstance(value.rebuilt_from, RebuildSource) or value.operation == "published"
                    or value.rebuilt_from.withdrawn_version >= value.version
                    or value.rebuilt_from.first_draft_version > value.source.version):
                raise PublicationError("Publication has an invalid withdrawn rebuild source.")
        elif value.operation == "republished":
            raise PublicationError("Republication requires an explicit withdrawn rebuild.")
        if value.operation == "restored":
            if (type(value.restored_from) is not tuple or len(value.restored_from) != 2
                    or not isinstance(value.restored_from[1], SeatKey)
                    or not 1 <= _version(value.restored_from[0]) < value.version):
                raise PublicationError("Restoration requires an earlier immutable seat source.")
        elif value.restored_from is not None:
            raise PublicationError("Only restoration can carry a restored seat source.")
    except (ValueError, TypeError, AttributeError) as error:
        if isinstance(error, PublicationError):
            raise
        raise PublicationError("The publication snapshot violates its frozen rules.") from error


def _live_plan(plan, changes, *, people, leaves, occupied, weekday_consents=(), occupancy_exceptions=(), assignment_exceptions=(), ordinary_history=None):
    try:
        # Draft locks constrain editing/regeneration, not an explicitly confirmed
        # publication correction. Its receipt is the authority for changed seats.
        return edit_draft(plan, changes, people=people, leaves=leaves, occupied=occupied, occupancy_exceptions=occupancy_exceptions,
                          assignment_exceptions=assignment_exceptions,
                          **({"ordinary_history": ordinary_history} if isinstance(plan, WeeklyDraft) else {}),
                          locks=tuple(key for key in plan.locks if key not in changes),
                          **({"weekday_consents": weekday_consents} if weekday_consents else {}))
    except (DraftError, ValueError, TypeError) as error:
        raise PublicationError("The proposed complete publication no longer meets live eligibility.") from error


def publish_draft(source, draft, *, command_id, people, leaves=(), occupied=(), approvals=(), draft_returns=(),
                  occupancy_exceptions=(), assignment_exceptions=(), ordinary_history=None):
    if getattr(draft, "retained_weekdays", ()) or getattr(draft, "weekday_consents", ()):
        raise PublicationError("A new publication cannot reuse a retained assignment's weekday exception.")
    if not isinstance(source, DraftSource) or DraftSource.capture(source.identity, source.version, draft) != source:
        raise PublicationError("The draft differs from the reviewed source.")
    if draft.occupancy_exceptions or draft.assignment_exceptions:
        raise PublicationError("A source draft cannot carry publication exceptions.")
    validate_transfers(source, draft, draft_returns)
    if draft_returns:
        changes = {item.seat: item.to_person for item in draft_returns}
        try:
            plan = edit_draft(draft, changes, people=people, leaves=leaves, occupied=occupied,
                weekday_consents=transfer_grants(source, draft, draft_returns),
                **({"ordinary_history": ordinary_history} if isinstance(draft, WeeklyDraft) else {}))
        except (DraftError, ValueError) as error:
            raise PublicationError("The complete draft-return result violates live eligibility or locks.") from error
    else:
        plan = _live_plan(draft, {}, people=people, leaves=leaves, occupied=occupied,
                          occupancy_exceptions=occupancy_exceptions, assignment_exceptions=assignment_exceptions, ordinary_history=ordinary_history)
    if not preserves_initial_cells(draft, plan, draft_returns):
        raise PublicationError("Authoritative names changed; refresh and review the draft before publishing.")
    reason = "Administrative initial publication" if occupancy_exceptions or assignment_exceptions else "Roster published"
    result = PublicationRevision(PublicationId("ROSTER-" + source.identity[6:]), 1, source, plan,
                                 "published", "published", normalize_command_id(command_id), reason,
                                 tuple(sorted(approvals, key=lambda item: item.seat.value)), draft_returns=draft_returns)
    validate_publication(result)
    return result


def _reopen_plan(plan, seats):
    """Open only the named individual seats using the original reviewed policy."""
    try:
        exceptions = replace(plan.exceptions, reopened=(*plan.exceptions.reopened, *seats))
        if isinstance(plan, CpDraft):
            return revise_cp_exceptions(plan, exceptions, people=plan.people, leaves=plan.leaves, occupied=plan.occupied)
        # Reconstruct the reviewed seats without applying today's limits to a
        # historical intermediate plan. Corrections check the final live plan.
        return exception_layout(plan, exceptions)
    except ValueError as error:
        raise PublicationError(str(error)) from error


def correct_publication(current, changes, *, reason, command_id, people, leaves=(), occupied=(), retained_weekdays=(), weekday_consents=(), occupancy_exceptions=(), assignment_exceptions=(), reopen=None, ordinary_history=None):
    validate_publication(current)
    if current.status != "published":
        raise PublicationError("Only a current published series can be corrected.")
    if type(changes) is not dict or (not changes and not occupancy_exceptions and not assignment_exceptions):
        raise PublicationError("Explicit actual-date changes are required.")
    if (type(retained_weekdays) is not tuple or any(not isinstance(item, RetainedWeekday) for item in retained_weekdays)
            or len({item.seat for item in retained_weekdays}) != len(retained_weekdays)):
        raise PublicationError("Retained weekday input must identify unique typed assignments.")
    people = continuing_questionnaire_people(current, changes, people)
    # Reopening or filling an empty post must leave all other labels intact.
    # A replacement on an occupied post keeps the reviewed directory name.
    assigned = {cell.key: cell.prefect_id for cell in current.plan.cells if cell.state == "assigned"}
    replacements = {person_id for key, person_id in changes.items() if key in assigned}
    retained_ids = set(assigned.values()) - replacements
    previous = {p.id: p for p in current.plan.people if p.id in retained_ids}
    live_people = tuple(
        replace(person, name=previous[person.id].name, class_name=previous[person.id].class_name)
        if person.id in previous else person for person in people)
    plan = current.plan
    if reopen is not None:
        if (not isinstance(reopen, SeatKey) or set(changes) != {reopen}
                or not any(cell.key == reopen and cell.state in {"business_closed", "unavailable"} for cell in plan.cells)
                or weekday_consents or occupancy_exceptions or assignment_exceptions):
            raise PublicationError("Choose one closed seat without adding any assignment exception.")
        plan = _reopen_plan(plan, (reopen,))
    if (type(weekday_consents) is not tuple or any(not isinstance(item, WeekdayConsent) for item in weekday_consents)
            or (weekday_consents and not isinstance(plan, WeeklyDraft))
            or any(item.source_kind != "publication" or item.schedule_id != current.identity.value
                   or item.source_version != current.version for item in weekday_consents)):
        raise PublicationError("New receiving consent must bind this current weekly publication.")
    if retained_weekdays:
        by_seat = {item.seat: item for item in plan.retained_weekdays}
        for item in retained_weekdays:
            if (item.schedule_id != current.identity.value
                    or (item.source_version != current.version and item not in plan.retained_weekdays)):
                raise PublicationError("A retention must originate at this version or continue without interruption.")
            if item.seat in by_seat and by_seat[item.seat] != item:
                raise PublicationError("Existing retention evidence cannot be silently replaced.")
            by_seat.setdefault(item.seat, item)
        plan = replace(plan, retained_weekdays=tuple(sorted(by_seat.values(), key=lambda item: item.seat.value)))
    plan = _live_plan(plan, changes, people=live_people, leaves=leaves, occupied=occupied,
                      weekday_consents=weekday_consents, occupancy_exceptions=occupancy_exceptions, assignment_exceptions=assignment_exceptions, ordinary_history=ordinary_history)
    if (plan.cells == current.plan.cells and plan.occupancy_exceptions == current.plan.occupancy_exceptions
            and plan.assignment_exceptions == current.plan.assignment_exceptions):
        raise PublicationError("The proposed correction makes no change.")
    result = replace(current, version=_version(current.version + 1), plan=plan, operation="corrected",
                     command_id=normalize_command_id(command_id), reason=_text(reason, "Correction reason"), restored_from=None)
    validate_publication(result)
    _validate_questionnaire_continuity(current, result)
    return result


def republish_draft(current, source, draft, rebuild, *, command_id, people, leaves=(), occupied=(), approvals=(), draft_returns=(), ordinary_history=None):
    """Append to a withdrawn series only from its explicitly rebuilt draft."""
    validate_publication(current)
    if (current.status != "withdrawn" or not isinstance(rebuild, RebuildSource)
            or rebuild.withdrawn_version != current.version
            or rebuild.first_draft_version <= current.source.version):
        raise PublicationError("Review an explicit rebuild of this withdrawn version before republication.")
    fresh = publish_draft(source, draft, command_id=command_id, people=people,
                          leaves=leaves, occupied=occupied, approvals=approvals, draft_returns=draft_returns, ordinary_history=ordinary_history)
    result = replace(fresh, version=_version(current.version + 1), operation="republished",
                     reason="Roster explicitly republished", rebuilt_from=rebuild)
    validate_transition(current, result, draft)
    return result


def restore_slot(current, historical, seat, *, reason, command_id, people, leaves=(), occupied=(), retained_weekdays=(), ordinary_history=None):
    validate_publication(current)
    validate_publication(historical)
    if historical.identity != current.identity or historical.version >= current.version or historical.status != "published":
        raise PublicationError("Choose an earlier published revision of this same series.")
    original = next((cell for cell in historical.plan.cells if cell.key == seat), None)
    if original is None or original.state != "assigned":
        raise PublicationError("The historical seat has no person to restore.")
    result = correct_publication(current, {seat: original.prefect_id}, reason=reason, command_id=command_id,
                                  people=people, leaves=leaves, occupied=occupied, retained_weekdays=retained_weekdays, ordinary_history=ordinary_history)
    result = replace(result, operation="restored", restored_from=(historical.version, seat))
    validate_publication(result)
    return result


def withdraw_publication(current, *, reason, command_id):
    validate_publication(current)
    if current.status != "published":
        raise PublicationError("This series is already withdrawn.")
    result = replace(current, version=_version(current.version + 1), status="withdrawn", operation="withdrawn",
                     command_id=normalize_command_id(command_id), reason=_text(reason, "Withdrawal reason"), restored_from=None)
    validate_publication(result)
    return result


def publication_candidates(current, seat, *, people, leaves=(), occupied=(), ordinary_history=None):
    return publication_candidate_review(current, seat, people=people, leaves=leaves, occupied=occupied, ordinary_history=ordinary_history).eligible


def publication_candidate_review(current, seat, *, people, leaves=(), occupied=(), retained_weekdays=(), reopen=False, ordinary_history=None, friday_history=None):
    from .candidate_review import CandidateReview, ExcludedCandidate, review_candidates
    validate_publication(current)
    before = next((cell for cell in current.plan.cells if cell.key == seat), None)
    eligible_states = {"business_closed", "unavailable"} if reopen else {"assigned", "vacant"}
    if current.status != "published" or before is None or before.state not in eligible_states:
        raise PublicationError("Choose a published seat in the expected state for candidate review.")
    plan = _reopen_plan(current.plan, (seat,)) if reopen else current.plan
    review = review_candidates(plan, seat, people=people, leaves=leaves, occupied=occupied,
                               ordinary_history=ordinary_history, friday_history=friday_history, published=True)
    candidates, excluded = [], list(review.excluded)
    for person in review.eligible:
        try:
            correct_publication(current, {seat: person.id}, reason="Candidate eligibility check", command_id="candidate-check",
                                  people=people, leaves=leaves, occupied=occupied, retained_weekdays=retained_weekdays,
                                  reopen=seat if reopen else None, ordinary_history=ordinary_history)
        except PublicationError:
            unchanged = person.id == before.prefect_id and person.name == before.prefect_name
            excluded.append(ExcludedCandidate(person, ("unchanged" if unchanged else "plan_conflict",)))
            continue
        candidates.append(person)
    evidence = dict(review.ranking_evidence)
    return CandidateReview(tuple(candidates), tuple(sorted(excluded, key=lambda item: (item.person.name, item.person.id))),
                           tuple((person.id, evidence[person.id]) for person in candidates if person.id in evidence))


def validate_transition(previous, current, source_draft):
    """Validate history/source linkage, not just one independently valid document."""
    validate_publication(current)
    _check_transition(previous, current, source_draft, encode_draft(source_draft))


def _check_transition(previous, current, source_draft, canonical_source):
    """Both entry points validate the current revision and the source draft first."""
    if DraftSource._from_canonical(current.source.identity, current.source.version, canonical_source) != current.source:
        raise PublicationError("Publication source does not match immutable draft history.")
    if source_draft.exceptions.reopened:
        raise PublicationError("The reviewed source draft cannot contain published seat reopenings.")
    openings = current.plan.exceptions.reopened
    source_plan = _reopen_plan(source_draft, openings) if openings else source_draft
    if (current.plan.policy_ref != source_draft.policy_ref or current.plan.schedule != source_plan.schedule
            or getattr(current.plan, 'effective_policies', ()) != getattr(source_draft, 'effective_policies', ())
            or getattr(current.plan, 'operational_events', ()) != getattr(source_draft, 'operational_events', ())
            or getattr(current.plan, 'operational_calendar_versions', ()) != getattr(source_draft, 'operational_calendar_versions', ())
            or current.plan.custom != source_draft.custom
            or current.plan.exceptions != source_plan.exceptions
            or getattr(current.plan, "assist_mode", None) != getattr(source_draft, "assist_mode", None)
            or getattr(current.plan, "history_multiplier", None) != getattr(source_draft, "history_multiplier", None)
            or getattr(current.plan, "start", None) != getattr(source_draft, "start", None)
            or getattr(current.plan, "end", None) != getattr(source_draft, "end", None)):
        raise PublicationError("Publication cannot change its reviewed policy or slot structure.")
    origin = source_draft if previous is None or current.operation == "republished" else previous.plan
    if isinstance(current.plan, WeeklyDraft):
        from .daily_assist import supersede_choices
        # Reopening a closed duty as a vacancy also replaces a fixed choice.
        original = {cell.key: (cell.state, cell.prefect_id) for cell in origin.cells}
        changes = {cell.key: cell.prefect_id for cell in current.plan.cells
                   if original.get(cell.key) != (cell.state, cell.prefect_id)}
        if (current.plan.assist_choices != supersede_choices(origin.assist_choices, changes)
                or current.plan.generation_seed != origin.generation_seed):
            raise PublicationError("Publication cannot rewrite daily Assist planning provenance without an explicit assignment transition.")
        if current.plan.supervisor_history != origin.supervisor_history:
            raise PublicationError("Publication cannot rewrite the Supervisor rotation's recorded history.")
        if current.plan.ordinary_generation != origin.ordinary_generation:
            raise PublicationError("Publication cannot rewrite the recorded ordinary generation.")
        if current.plan.supervisor_generation != origin.supervisor_generation:
            raise PublicationError("Publication cannot rewrite the recorded Supervisor generation.")
    elif current.plan.cp_generation != origin.cp_generation:
        raise PublicationError("Publication cannot rewrite the recorded CP generation.")
    if previous is None:
        if (current.version != 1 or current.operation != "published"
                or source_draft.occupancy_exceptions or source_draft.assignment_exceptions
                or not preserves_initial_cells(source_draft, current.plan, current.draft_returns)
                or getattr(current.plan, "weekday_consents", ()) != transfer_grants(current.source, source_draft, current.draft_returns)):
            raise PublicationError("Initial publication must preserve exactly the reviewed draft cells.")
        return
    validate_publication(previous)
    _validate_questionnaire_continuity(previous, current)
    for item in current.plan.occupancy_exceptions + current.plan.assignment_exceptions:
        if item not in previous.plan.occupancy_exceptions + previous.plan.assignment_exceptions and item.source_version != previous.version:
            raise PublicationError("An occupancy exception cannot jump across a removed assignment.")
    old_cells = {(cell.key, cell.prefect_id) for cell in previous.plan.cells if cell.state == "assigned"}
    previous_retained = getattr(previous.plan, "retained_weekdays", ())
    prior_consents = getattr(previous.plan, "weekday_consents", ())
    for item in getattr(current.plan, "weekday_consents", ()):
        if item.source_kind == "draft" and current.operation == "republished":
            continue
        if item in prior_consents:
            if (item.seat, item.person_id) not in old_cells:
                raise PublicationError("Consent cannot jump across a replaced assignment.")
        elif item.source_version != previous.version or (item.seat, item.person_id) in old_cells:
            raise PublicationError("New consent must originate at this receiving-assignment transition.")
    for item in getattr(current.plan, "retained_weekdays", ()):
        if ((item.seat, item.person_id) not in old_cells
                or (item not in previous_retained and item.source_version != previous.version)):
            raise PublicationError("Retained weekday history cannot jump across a replaced or withdrawn assignment.")
    if current.operation == "republished":
        rebuild = current.rebuilt_from
        if (previous.status != "withdrawn" or current.identity != previous.identity
                or current.version != previous.version + 1 or current.source.identity != previous.source.identity
                or rebuild.withdrawn_version != previous.version
                or not previous.source.version < rebuild.first_draft_version <= current.source.version
                or current.plan.schedule.mode != previous.plan.schedule.mode
                or (current.plan.custom is None) != (previous.plan.custom is None)
                or (current.plan.custom is None and current.plan.schedule.mode is ScheduleMode.WEEKLY and current.plan.schedule.dates != previous.plan.schedule.dates)
                or current.plan.policy_ref.year_start != previous.plan.policy_ref.year_start
                or not preserves_initial_cells(source_draft, current.plan, current.draft_returns)
                or getattr(current.plan, "weekday_consents", ()) != transfer_grants(current.source, source_draft, current.draft_returns)
                or current.command_id == previous.command_id):
            raise PublicationError("Republication must follow this withdrawal and its newly reviewed draft.")
        return
    if (previous.status != "published" or current.identity != previous.identity or current.source != previous.source
            or current.version != previous.version + 1 or current.approvals != previous.approvals
            or current.rebuilt_from != previous.rebuilt_from or current.draft_returns != previous.draft_returns
            or current.command_id == previous.command_id):
        raise PublicationError("Publication history must append to the same active series and source.")
    previous_openings = set(previous.plan.exceptions.reopened)
    added = set(openings) - previous_openings
    if previous_openings - set(openings) or (added and (
            current.operation != "corrected" or len(added) != 1
            or any(before != after for before, after in zip(previous.plan.cells, current.plan.cells, strict=True)
                   if before.key not in added))):
        raise PublicationError("A reopening must append one seat and retain every other assignment.")
    if current.operation == "withdrawn":
        if current.plan != previous.plan:
            raise PublicationError("Withdrawal cannot rewrite the historical plan.")
    elif (current.plan.cells == previous.plan.cells and current.plan.occupancy_exceptions == previous.plan.occupancy_exceptions
            and current.plan.assignment_exceptions == previous.plan.assignment_exceptions):
        raise PublicationError("A correction or restoration must change the current plan.")


def effective_occupancy(current_versions):
    from .occupancy import minute_of_day
    seen = set()
    result = []
    people_dates = defaultdict(list)
    current_versions = tuple(current_versions)
    grants = tuple(grant for value in current_versions for grant in value.plan.occupancy_exceptions)
    for current in current_versions:
        validate_publication(current)
        if current.identity in seen:
            raise PublicationError("Read exactly one current version per publication series.")
        seen.add(current.identity)
        if current.status != "published":
            continue
        rows = rows_by_seat(current.plan.schedule)
        for cell in current.plan.cells:
            if cell.state != "assigned":
                continue
            mode = current.plan.schedule.mode
            own = occupancy_rules.fact_for(current.plan, current.identity.value, cell)
            # pair_rules only compares duties on the same or adjacent school dates.
            ordinal = cell.key.duty_date.toordinal()
            for day in (ordinal, ordinal - 1, ordinal + 1):
                for previous in people_dates.get((cell.prefect_id, day), ()):
                    rules = occupancy_rules.pair_rules(previous, own, plan=current.plan)
                    if rules and not occupancy_rules.accepts(grants, previous, own):
                        if "same_day" in rules:
                            raise PublicationError("Current publications contain duplicate dates without exact administrative exception evidence.")
                        raise PublicationError("Current publications contain consecutive ordinary occupancy without an exact administrative exception.")
            people_dates[cell.prefect_id, ordinal].append(own)
            row = rows[cell.key]
            result.append(OccupiedSeat(cell.prefect_id, cell.key.duty_date, mode,
                                       current.identity, current.version, cell.key,
                                       minute_of_day(row.service.start), minute_of_day(row.service.end)))
    return tuple(sorted(result, key=lambda item: (item.person_id, item.duty_date, item.schedule_id.value, item.seat.value)))


def ordinary_contributions(current_versions):
    current_versions = tuple(current_versions)
    plans = {current.identity: current.plan for current in current_versions}
    by_person = defaultdict(list)
    for item in effective_occupancy(current_versions):
        if item.mode is ScheduleMode.WEEKLY:
            by_person[item.person_id].append(item)
    return tuple(OrdinaryContribution(identity, sum(ordinary_duty_weight(item.seat.business,
                     plan_policy(plans[item.schedule_id], item.duty_date)) for item in items), len(items), tuple(items))
                 for identity, items in sorted(by_person.items()))


def _key(seat):
    return [seat.duty_date.isoformat(), seat.business.value, seat.seat_index]


def _payload(value, plan_document):
    return {"schemaVersion": 2 if value.draft_returns else 1,
            **({"draftReturns": [[[item.reviewed_source.identity, item.reviewed_source.version, item.reviewed_source.digest],
                item.request_id, item.request_version, item.proposal_digest, item.obligation_id, _key(item.seat),
                item.from_person, item.to_person, item.one_off] for item in value.draft_returns]} if value.draft_returns else {}),
            "identity": value.identity.value, "version": value.version,
            "source": [value.source.identity, value.source.version, value.source.digest],
            "plan": plan_document, "status": value.status, "operation": value.operation,
            "command": value.command_id, "reason": value.reason,
            "approvals": [[_key(item.seat), item.reference, item.reason, item.source, item.actor_mode, item.actor_subject, item.command_id]
                          for item in value.approvals],
            "restoredFrom": None if value.restored_from is None else [value.restored_from[0], _key(value.restored_from[1])],
            "rebuiltFrom": None if value.rebuilt_from is None else [value.rebuilt_from.withdrawn_version,
                value.rebuilt_from.first_draft_version, value.rebuilt_from.command_id]}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def encode_publication(value):
    validate_publication(value)
    return _json(_payload(value, encode_draft(value.plan)))


def decode_publication(document):
    return _decode_publication(document)[0]


def decode_publication_with_canonical(document):
    """Return the verified revision and its canonical JSON for exact storage checks."""
    value, canonical, _ = _decode_publication(document)
    return value, canonical


def decode_publication_and_source(document, source_document):
    """Decode both sides of a joined row, sharing only an identical verified plan."""
    row = _with_source(_decode_publication(document), source_document)
    return row.value, row.canonical, row.source


@dataclass(frozen=True)
class _PublicationPair:
    value: PublicationRevision
    canonical: str
    source: WeeklyDraft | CpDraft
    source_canonical: str

    def validate_transition(self, previous):
        _check_transition(previous, self.value, self.source, self.source_canonical)


def _with_source(parsed, source_document):
    value, canonical, plan_document = parsed
    if plan_document == source_document:
        return _PublicationPair(value, canonical, value.plan, plan_document)
    source, source_canonical = decode_draft_with_canonical(source_document)
    return _PublicationPair(value, canonical, source, source_canonical)


class PublicationRead:
    """Share decoded revision text within one page read, never access decisions."""

    def __init__(self, *, landing=None):
        self._landing = landing
        self._parsed = {}
        self._current = {}

    def revision(self, document, *, keep):
        if keep:
            parsed = self._parsed.get(document)
            if parsed is None:
                parsed = _decode_publication(document)
                self._parsed[document] = parsed
            return parsed[:2]
        if self._current:
            value = self._current.pop(self._key(document), None)
            if value is not None:
                return value, document
        return decode_publication_with_canonical(document)

    @staticmethod
    def _key(document):
        # Keep a lossless key instead of a second copy of every frozen plan.
        return zlib.compress(document.encode('utf-8'), 1)

    def publication(self, document, source_document):
        parsed = self._parsed.get(document)
        if parsed is None:
            parsed = _decode_publication(document)
            if self._landing is not None:
                value, canonical, _ = parsed
                if value.identity.value == self._landing:
                    self._parsed[document] = parsed
                else:
                    self._current[self._key(canonical)] = value
        return _with_source(parsed, source_document)

    def previous(self, document):
        parsed = self._parsed.get(document)
        return parsed[0] if parsed else decode_publication(document)


def _decode_publication(document):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise PublicationError("Duplicate publication field.")
            result[key] = value
        return result

    def reject(_):
        raise PublicationError("Non-finite publication JSON.")

    def key(raw):
        if type(raw) is not list or len(raw) != 3:
            raise PublicationError("Invalid publication seat.")
        return SeatKey(date.fromisoformat(raw[0]), parse_business_id(raw[1]), raw[2])

    try:
        if type(document) is not str:
            raise PublicationError("A publication document must be JSON text.")
        raw = json.loads(document, object_pairs_hook=unique, parse_constant=reject)
        plan, plan_document = decode_draft_with_canonical(raw["plan"])
        value = PublicationRevision(PublicationId(raw["identity"]), raw["version"], DraftSource(*raw["source"]),
                                     plan, raw["status"], raw["operation"], raw["command"], raw["reason"],
                                     tuple(ApprovalEvidence(key(item[0]), *item[1:]) for item in raw["approvals"]),
                                     None if raw["restoredFrom"] is None else (raw["restoredFrom"][0], key(raw["restoredFrom"][1])),
                                     None if raw["rebuiltFrom"] is None else RebuildSource(*raw["rebuiltFrom"]),
                                     tuple(DraftReturnTransfer(DraftSource(*item[0]), *item[1:5], key(item[5]), *item[6:])
                                           for item in raw.get("draftReturns", [])))
        _validate_publication_fields(value)
        canonical = _json(_payload(value, plan_document))
        if canonical != _json(raw):
            raise PublicationError("Publication contains noncanonical or unknown fields.")
        return value, canonical, plan_document
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError) as error:
        raise PublicationError("The saved publication is invalid; it cannot be replaced with defaults.") from error
