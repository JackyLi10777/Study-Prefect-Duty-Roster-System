"""Neutral Phase B exchange contract. No team policy, credentials or network.

Snapshots are authoritative only for their explicit date/status coverage when
marked complete. Partial omissions never cancel duties. Event identity and
source ordering are independent from assignment identity and version.
"""
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
import hashlib
import json
from zoneinfo import ZoneInfo
from .occupancy import AssignmentInterval

SCHEMA = "service-weave.phase-b/1"


def _id(value):
    if type(value) is not str or not 1 <= len(value) <= 160 or value != value.strip() or any(ord(char) < 32 for char in value):
        raise ValueError("Use a bounded stable identifier, not a display-name match.")
    return value


def _version(value, *, zero=False):
    if type(value) is not int or not (0 if zero else 1) <= value <= 2**63-1:
        raise ValueError("Use an explicit nonnegative base or positive source version.")
    return value


def _date(value):
    result = date.fromisoformat(value)
    if type(value) is not str or result.isoformat() != value:
        raise ValueError("Use an ISO actual date.")
    return result


def _time(value):
    if type(value) is not str:
        raise ValueError("Use an explicit UTC observation time.")
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset().total_seconds() != 0:
        raise ValueError("Source observation/freshness times require UTC, not server-local defaults.")
    return result.astimezone(timezone.utc)


def _fields(value, keys):
    if type(value) is not dict or set(value) != set(keys.split()):
        raise ValueError("Unexpected or missing Phase B contract fields.")


@dataclass(frozen=True)
class Coverage:
    start: date
    end: date
    statuses: tuple[str, ...]
    complete: bool
    observed_at: datetime
    fresh_until: datetime
    timezone: str

    def __post_init__(self):
        if (type(self.start) is not date or type(self.end) is not date or self.start > self.end
                or type(self.statuses) is not tuple or not self.statuses
                or tuple(sorted(set(self.statuses))) != self.statuses or set(self.statuses) - {"hard", "soft"}
                or type(self.complete) is not bool or self.observed_at.tzinfo is None or self.fresh_until.tzinfo is None
                or self.observed_at >= self.fresh_until):
            raise ValueError("Declare exact inclusive date/status coverage and explicit observation/freshness bounds.")
        ZoneInfo(self.timezone)

    def covers(self, assignment):
        return self.start <= assignment.duty_date <= self.end and assignment.status in self.statuses

    def payload(self):
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "statuses": list(self.statuses),
                "complete": self.complete, "observedAt": self.observed_at.isoformat(),
                "freshUntil": self.fresh_until.isoformat(), "timezone": self.timezone}

    @classmethod
    def decode(cls, raw):
        _fields(raw, "start end statuses complete observedAt freshUntil timezone")
        if type(raw["statuses"]) is not list:
            raise ValueError("Coverage statuses require an explicit list.")
        return cls(_date(raw["start"]), _date(raw["end"]), tuple(raw["statuses"]), raw["complete"],
                   _time(raw["observedAt"]), _time(raw["freshUntil"]), _id(raw["timezone"]))


@dataclass(frozen=True)
class SourceAssignment:
    identity: str
    version: int
    person_key: str
    duty_date: date
    start_minute: int
    end_minute: int
    status: str

    def __post_init__(self):
        _id(self.identity)
        _id(self.person_key)
        _version(self.version)
        if (type(self.duty_date) is not date or self.status not in {"hard", "soft"}
                or type(self.start_minute) is not int or type(self.end_minute) is not int
                or not 0 <= self.start_minute < self.end_minute <= 1440):
            raise ValueError("An external assignment needs an actual date and a half-open interval, with hard/soft status.")

    def payload(self):
        return {"id": self.identity, "version": self.version, "personKey": self.person_key, "date": self.duty_date.isoformat(),
                "startMinute": self.start_minute, "endMinute": self.end_minute, "status": self.status}

    @classmethod
    def decode(cls, raw):
        _fields(raw, "id version personKey date startMinute endMinute status")
        return cls(raw["id"], raw["version"], raw["personKey"], _date(raw["date"]), raw["startMinute"], raw["endMinute"], raw["status"])


@dataclass(frozen=True)
class SourceBatch:
    namespace: str
    team_id: str
    event_id: str
    revision: int
    base_revision: int
    kind: str
    coverage: Coverage
    assignments: tuple[SourceAssignment, ...]
    cancellations: tuple[tuple[str, int], ...]

    def __post_init__(self):
        for value in (self.namespace, self.team_id, self.event_id):
            _id(value)
        _version(self.revision)
        _version(self.base_revision, zero=True)
        if (self.kind not in {"snapshot", "delta"} or self.revision <= self.base_revision
                or not isinstance(self.coverage, Coverage) or type(self.assignments) is not tuple
                or type(self.cancellations) is not tuple or len(self.assignments)+len(self.cancellations) > 1000):
            raise ValueError("Use an ordered snapshot/delta with at most 1000 explicit records per batch.")
        identities = []
        for item in self.assignments:
            if not isinstance(item, SourceAssignment) or item.version > self.revision or not self.coverage.covers(item):
                raise ValueError("Assignments must fall inside the batch's declared status/date coverage and source revision.")
            identities.append(item.identity)
        for item in self.cancellations:
            if type(item) is not tuple or len(item) != 2:
                raise ValueError("Cancellation needs an assignment ID and source version.")
            _id(item[0])
            _version(item[1])
            if item[1] > self.revision:
                raise ValueError("A cancellation cannot come from a future source revision.")
            identities.append(item[0])
        if len(set(identities)) != len(identities):
            raise ValueError("An assignment cannot be repeated or both replaced and cancelled in one batch.")

    def payload(self):
        return {"schema": SCHEMA, "namespace": self.namespace, "teamId": self.team_id, "eventId": self.event_id,
            "revision": self.revision, "baseRevision": self.base_revision, "kind": self.kind, "coverage": self.coverage.payload(),
            "assignments": [item.payload() for item in self.assignments], "cancellations": [list(item) for item in self.cancellations]}

    @property
    def digest(self):
        return hashlib.sha256(json.dumps(self.payload(), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    @classmethod
    def decode(cls, raw):
        _fields(raw, "schema namespace teamId eventId revision baseRevision kind coverage assignments cancellations")
        if raw["schema"] != SCHEMA or type(raw["assignments"]) is not list or type(raw["cancellations"]) is not list:
            raise ValueError("Select the explicit Phase B schema and list-valued records.")
        return cls(raw["namespace"], raw["teamId"], raw["eventId"], raw["revision"], raw["baseRevision"], raw["kind"],
            Coverage.decode(raw["coverage"]), tuple(SourceAssignment.decode(item) for item in raw["assignments"]),
            tuple(tuple(item) for item in raw["cancellations"]))


@dataclass(frozen=True)
class SourceState:
    namespace: str
    team_id: str
    revision: int = 0
    coverage: Coverage | None = None
    assignments: tuple[SourceAssignment, ...] = ()
    tombstones: tuple[tuple[str, int], ...] = ()
    events: tuple[tuple[str, str], ...] = ()

    def payload(self):
        return {"namespace": self.namespace, "teamId": self.team_id, "revision": self.revision,
            "coverage": self.coverage.payload() if self.coverage else None,
            "assignments": [item.payload() for item in self.assignments], "tombstones": [list(item) for item in self.tombstones],
            "events": [list(item) for item in self.events]}

    @classmethod
    def decode(cls, raw):
        _fields(raw, "namespace teamId revision coverage assignments tombstones events")
        result = cls(_id(raw["namespace"]), _id(raw["teamId"]), _version(raw["revision"], zero=True),
            Coverage.decode(raw["coverage"]) if raw["coverage"] is not None else None,
            tuple(SourceAssignment.decode(item) for item in raw["assignments"]),
            tuple((_id(item[0]), _version(item[1])) for item in raw["tombstones"]), tuple(tuple(item) for item in raw["events"]))
        if (result.payload() != raw or len({item.identity for item in result.assignments}) != len(result.assignments)
                or len(dict(result.events)) != len(result.events) or len(dict(result.tombstones)) != len(result.tombstones)
                or any(item.version > result.revision for item in result.assignments)
                or any(version > result.revision for _, version in result.tombstones)):
            raise ValueError("Invalid canonical source state.")
        return result


def apply_batch(state, batch):
    """Pure proposal; caller owns authentication, transaction and durable receipt."""
    if not isinstance(state, SourceState) or not isinstance(batch, SourceBatch):
        raise ValueError("Use typed source state and batch values.")
    if (state.namespace, state.team_id) != (batch.namespace, batch.team_id):
        raise ValueError("A source cannot mutate another namespace or team's facts.")
    seen = dict(state.events)
    if batch.event_id in seen:
        if seen[batch.event_id] != batch.digest:
            raise ValueError("The source event ID was reused for different content.")
        return state  # replay neither rewinds current state nor refreshes freshness
    if batch.base_revision != state.revision or batch.revision <= state.revision:
        raise ValueError("Source state changed or a delta predecessor is missing; review/reconcile the source.")
    if state.coverage and (batch.coverage.observed_at < state.coverage.observed_at or batch.coverage.timezone != state.coverage.timezone):
        raise ValueError("A source cannot regress observation time or silently change its timezone.")
    rows, tombstones = {item.identity: item for item in state.assignments}, dict(state.tombstones)
    for identity, version in batch.cancellations:
        previous = rows.get(identity)
        if previous and not batch.coverage.covers(previous):
            raise ValueError("Cancellation of a known assignment must lie within explicit coverage.")
        if version <= max(previous.version if previous else 0, tombstones.get(identity, 0)):
            raise ValueError("Cancellation is older than the current assignment or tombstone.")
        rows.pop(identity, None)
        tombstones[identity] = version
    for item in batch.assignments:
        previous = rows.get(item.identity)
        if item.version <= tombstones.get(item.identity, 0) or previous and (
                item.version < previous.version or item.version == previous.version and item != previous):
            raise ValueError("A stale assignment cannot overwrite a newer fact or revive a cancellation.")
        rows[item.identity] = item
    if batch.kind == "snapshot" and batch.coverage.complete:
        supplied = {item.identity for item in batch.assignments}
        for identity, item in tuple(rows.items()):
            if batch.coverage.covers(item) and identity not in supplied:
                rows.pop(identity)
                tombstones[identity] = max(batch.revision, tombstones.get(identity, 0))
    return SourceState(state.namespace, state.team_id, batch.revision, batch.coverage,
        tuple(sorted(rows.values(), key=lambda item: item.identity)), tuple(sorted(tombstones.items())),
        state.events + ((batch.event_id, batch.digest),))


def project(state, mappings, *, now, timezone_name):
    """ID-only mapping; no names, account creation, implicit cancellation or clearance."""
    if type(now) is not datetime or now.tzinfo is None:
        raise ValueError("Projection needs an explicit aware clock.")
    ZoneInfo(timezone_name)
    coverage = state.coverage
    status = "missing" if coverage is None else ("timezone_mismatch" if coverage.timezone != timezone_name else
        "future_observation" if now < coverage.observed_at else "stale" if now >= coverage.fresh_until else
        "fresh_complete" if coverage.complete else "partial")
    hard, soft, unmatched = [], [], []
    for item in state.assignments:
        person = mappings.get((state.namespace, item.person_key))
        if person is None:
            unmatched.append(item.identity)
            continue
        _id(person)
        interval = AssignmentInterval(state.namespace, item.identity, item.version, state.team_id, person,
            item.duty_date, item.start_minute, item.end_minute)
        (hard if item.status == "hard" else soft).append(interval)
    return {"namespace": state.namespace, "teamId": state.team_id, "revision": state.revision,
        "coverageState": status, "coverage": coverage, "hard": tuple(hard), "soft": tuple(soft),
        "unmatchedAssignments": tuple(unmatched), "schoolWideClearance": False}


class SyntheticPhaseBAdapter:
    """In-memory deterministic adapter; explicitly NOT a real provider integration."""
    kind = "synthetic"

    def __init__(self, namespace, team_id):
        self.state = SourceState(_id(namespace), _id(team_id))

    def receive(self, payload):
        updated = apply_batch(self.state, SourceBatch.decode(payload))
        replayed = updated is self.state
        self.state = updated
        return {"revision": updated.revision, "replayed": replayed, "adapter": self.kind}
