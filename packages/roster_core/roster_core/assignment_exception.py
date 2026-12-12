"""Exact administrative eligibility exceptions; never change a person's profile.

The persistence boundary verifies the originating global-authority receipt.
Structural validity, membership, identity, occupancy and consent are separate.
"""
from dataclasses import dataclass

from roster_policy.configurable import ScheduleMode
from .assist_seats import plan_policy, plan_rotation, seat_qualification_failure
from .command_identity import normalize_command_id
from .effective_availability import available_for_seat
from .external_duties import ExternalDuties, decode_interval, interval_payload
from .occupancy_exception import OccupancyFact, fact_for

RULES = frozenset({"qualification", "availability", "leave", "external_overlap"})


@dataclass(frozen=True)
class AssignmentException:
    anchor: OccupancyFact
    rules: tuple[str, ...]
    command_id: str
    source_version: int
    external: ExternalDuties | None = None

    def __post_init__(self):
        if (not isinstance(self.anchor, OccupancyFact) or type(self.rules) is not tuple
                or not self.rules or any(type(rule) is not str for rule in self.rules)
                or not set(self.rules) <= RULES or tuple(sorted(set(self.rules))) != self.rules
                or normalize_command_id(self.command_id) != self.command_id
                or type(self.source_version) is not int or self.source_version < 0):
            raise ValueError("An assignment exception needs an exact duty, explicit supported rules and originating revision.")
        if ("external_overlap" in self.rules) != (self.external is not None) or self.external is not None and self.rules != ("external_overlap",):
            raise ValueError("A cross-team exception requires its exact hard intervals.")
        if self.external is not None:
            anchor = self.anchor
            if (not isinstance(self.external, ExternalDuties) or not self.external.hard or self.external.soft
                    or any(item.team_id == "study_prefects" or item.person_id != anchor.person_id
                           or item.duty_date != anchor.seat.duty_date
                           or max(item.start_minute, anchor.start_minute) >= min(item.end_minute, anchor.end_minute)
                           for item in self.external.hard)):
                raise ValueError("Every accepted external interval must overlap this exact Study duty.")

    def payload(self):
        result = [self.anchor.payload(), list(self.rules), self.command_id, self.source_version]
        if self.external is not None:
            result.extend([self.external.fingerprint, [interval_payload(item) for item in self.external.hard]])
        return result

    @classmethod
    def decode(cls, raw):
        if type(raw) is not list or len(raw) not in (4, 6):
            raise ValueError("Invalid assignment exception.")
        evidence = ExternalDuties(raw[4], tuple(decode_interval(row) for row in raw[5])) if len(raw) == 6 else None
        return cls(OccupancyFact.decode(raw[0]), tuple(raw[1]), raw[2], raw[3], evidence)


def canonical(values):
    values = tuple(values)
    if any(not isinstance(item, AssignmentException) for item in values) or len(set(values)) != len(values):
        raise ValueError("Assignment exceptions require unique typed grants.")
    if len({(item.anchor.key, rule) for item in values for rule in item.rules}) != sum(len(item.rules) for item in values):
        raise ValueError("An assignment rule cannot have competing exception proofs.")
    return tuple(sorted(values, key=lambda item: (item.anchor.key, item.rules, item.command_id)))


def _matches_external(grant, person):
    current = person.external_duties if person else None
    return (current is not None and current.fingerprint == grant.external.fingerprint
            and set(grant.external.hard) <= set(current.hard))


def retained(plan, cells, additions=(), *, people):
    assigned = {(cell.key, cell.prefect_id) for cell in cells if cell.state == "assigned"}
    current = {person.id: person for person in people}
    return canonical(tuple(item for item in plan.assignment_exceptions
        if (item.anchor.seat, item.anchor.person_id) in assigned
        and (item.external is None or _matches_external(item, current.get(item.anchor.person_id)))) + tuple(additions))


def validate(plan):
    grants = plan.assignment_exceptions
    if type(grants) is not tuple or canonical(grants) != grants:
        raise ValueError("Assignment exceptions require canonical order.")
    cells = {cell.key: cell for cell in plan.cells if cell.state == "assigned"}
    if len({item.anchor.schedule_id for item in grants}) > 1:
        raise ValueError("Assignment exception anchors belong to one publication.")
    people = {person.id: person for person in plan.people}
    for item in grants:
        cell = cells.get(item.anchor.seat)
        if cell is None or fact_for(plan, item.anchor.schedule_id, cell) != item.anchor:
            raise ValueError("An assignment exception cannot authorize a changed or removed duty.")
        if item.external is not None and not _matches_external(item, people.get(item.anchor.person_id)):
            raise ValueError("A cross-team exception does not match the frozen hard source and person mapping.")


def allowed(plan, cell):
    return frozenset(rule for grant in plan.assignment_exceptions
        if grant.anchor.seat == cell.key and grant.anchor.person_id == cell.prefect_id for rule in grant.rules)


def accepts_external(plan, cell, person, conflicts):
    accepted = {interval for item in plan.assignment_exceptions
                if item.anchor.seat == cell.key and item.anchor.person_id == person.id
                and item.external is not None and _matches_external(item, person)
                for interval in item.external.hard}
    return set(conflicts) <= accepted


def violations(plan, cell, person, leaves, *, retained_availability=False, continuing=False):
    """Return current eligibility violations; training is never grantable."""
    rules = set()
    if plan.schedule.mode is ScheduleMode.WEEKLY:
        rotation = plan_rotation(plan, cell.key.duty_date)
        policy = plan_policy(plan, cell.key.duty_date)
        failure = seat_qualification_failure(person, cell.key, rotation, policy)
        if failure == "training":
            rules.add("training")
        elif failure == "role":
            rules.add("qualification")
    profile = "cp" if plan.schedule.mode is ScheduleMode.CP else "weekly"
    if not retained_availability and not available_for_seat(person, cell.key, plan.schedule, rule_profile=profile, continuing=continuing):
        rules.add("availability")
    if (person.id, cell.key.duty_date) in leaves:
        rules.add("leave")
    return tuple(sorted(rules))
