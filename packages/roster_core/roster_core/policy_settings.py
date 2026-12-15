"""Immutable policy decisions shared by Official and Guest storage.

This Module owns policy validation, reset decisions and command identity. The
internal storage Seam owns only atomic revision/receipt persistence. Admission,
authorization and backup obligations belong to the outer workflow.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from threading import RLock
from typing import Literal, Protocol

from .command_identity import CommandIdentityError, normalize_command_id

from roster_policy.configurable import (
    BusinessId, BusinessSettings, ConfigurationError, DutyTimes, OrdinaryEligibility, OrdinaryAllocation, FixedAllocation, OrderedAllocation, SupervisorRotation, TimeWindow, WeeklyPolicy, allocation_people, default_weekly_policy, is_business_id,
)
from roster_policy.policy_codec import decode_weekly_policy, encode_weekly_policy


_MAX_POLICY_REVISION = 2**63 - 1


class PolicySettingsError(ValueError):
    """A policy-settings request is invalid."""


class PolicyNotFound(PolicySettingsError):
    """The requested school year or immutable revision does not exist."""


class PolicyVersionConflict(PolicySettingsError):
    """A new command was based on a revision that is no longer current."""


class PolicyCommandConflict(PolicySettingsError):
    """A command identity was reused for different work."""


class PolicyStorageError(PolicySettingsError):
    """Stored policy data could not be read or committed reliably."""


def _year(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 9998:
        raise PolicySettingsError("School year start must be an integer from 1 to 9998.")


def _revision(value: int) -> None:
    if type(value) is not int or not 1 <= value <= _MAX_POLICY_REVISION:
        raise PolicySettingsError("Policy revision must be a positive signed 64-bit integer.")


def _command(value: str) -> str:
    try:
        return normalize_command_id(value)
    except CommandIdentityError as error:
        raise PolicySettingsError("Policy command ID is invalid.") from error


@dataclass(frozen=True)
class PolicyRevision:
    year_start: int
    revision: int
    policy: WeeklyPolicy

    def __post_init__(self) -> None:
        _year(self.year_start)
        _revision(self.revision)
        if not isinstance(self.policy, WeeklyPolicy):
            raise PolicySettingsError("A policy revision requires WeeklyPolicy.")


ChangeValue = (str | int | float | bool | None | tuple[int, ...] | tuple[tuple[int, int, str], ...]
               | tuple[tuple[int, str | None, str | None], ...] | tuple[tuple[str, ...], ...] | OrdinaryEligibility | TimeWindow
               | OrdinaryAllocation | tuple[tuple[int, str | tuple[str, ...] | FixedAllocation | OrderedAllocation], ...])


@dataclass(frozen=True)
class PolicyChange:
    business: BusinessId
    field: str
    before: ChangeValue
    after: ChangeValue

    def __post_init__(self) -> None:
        if not is_business_id(self.business) or type(self.field) is not str:
            raise PolicySettingsError("A policy change requires a stable business identity.")
        for value in (self.before, self.after):
            valid = False
            if self.field in {"room", "display_name", "display_name_zh"}:
                valid = value is None or type(value) is str
            elif self.field == "capacity":
                valid = type(value) is int
            elif self.field == "workload_weight":
                valid = value is None or type(value) in (int, float)
            elif self.field == "eligibility":
                valid = value is None or type(value) is OrdinaryEligibility
            elif self.field == "allocation":
                valid = value is None or type(value) is OrdinaryAllocation
            elif self.field == "allocation_orders":
                valid = type(value) is tuple and all(
                    type(row) is tuple and len(row) == 2 and type(row[0]) is int
                    and (type(row[1]) in {FixedAllocation, OrderedAllocation}
                         or (type(row[1]) is str and row[1] == "manual")
                         or (type(row[1]) is tuple and all(type(item) is str for item in row[1]))) for row in value)
            elif self.field in {"enabled", "archived", "linked", "supervisor_rotation"}:
                valid = type(value) is bool
            elif self.field == "weekdays":
                valid = type(value) is tuple and all(type(day) is int for day in value)
            elif self.field == "assist_owners":
                valid = type(value) is tuple and all(type(row) is tuple and len(row) == 3
                    and type(row[0]) is int and type(row[1]) is int and type(row[2]) is str for row in value)
            elif self.field == "seat_display":
                valid = type(value) is tuple and all(type(row) is tuple and len(row) == 3
                    and type(row[0]) is int and all(item is None or type(item) is str for item in row[1:]) for row in value)
            elif self.field == "fallback_groups":
                valid = type(value) is tuple and all(type(group) is tuple and group
                    and all(type(person) is str for person in group) for group in value)
            elif self.field in {"opening", "service"}:
                valid = type(value) is TimeWindow
            if not valid:
                raise PolicySettingsError("A policy change has an invalid field or value type.")


@dataclass(frozen=True)
class ResetPreview:
    year_start: int
    expected_revision: int
    changes: tuple[PolicyChange, ...]
    target_policy: WeeklyPolicy

    def __post_init__(self) -> None:
        _year(self.year_start)
        _revision(self.expected_revision)
        if type(self.changes) is not tuple or not all(type(change) is PolicyChange for change in self.changes):
            raise PolicySettingsError("Reset changes require an immutable tuple of PolicyChange values.")
        # Revalidate nested values rather than relying on dataclass equality:
        # Python considers a forged True equal to the integer capacity 1.
        object.__setattr__(self, "changes", tuple(
            PolicyChange(change.business, change.field, change.before, change.after) for change in self.changes
        ))
        if not isinstance(self.target_policy, WeeklyPolicy):
            raise PolicySettingsError("A reset preview requires an explicit WeeklyPolicy target.")


@dataclass(frozen=True)
class StoredPolicyRevision:
    year_start: int
    revision: int
    document: str


PolicyOperation = Literal["initialize", "initialize_configured", "save", "reset"]


@dataclass(frozen=True)
class PolicyCopyPreview:
    source_year: int
    source_revision: int
    target_year: int
    sections: tuple[str, ...]
    policy: WeeklyPolicy


def validate_supervisor_fallback_people(policy: WeeklyPolicy, active_ids) -> None:
    """Only live local people can receive an explicit Supervisor fallback scope.

    Availability, leave and conflicts are evaluated for each actual duty date
    by the scheduler; this does not grant an account role or Friday eligibility.
    """
    rotation = policy.supervisor_rotation
    supervisor = next(post for post in policy.businesses if post.business is BusinessId.ASSIST_IN_CHARGE)
    if not supervisor.archived and rotation is not None and rotation.fallback_groups:
        known = frozenset(active_ids)
        if any(person not in known for group in rotation.fallback_groups for person in group):
            raise PolicySettingsError("Choose active people from this school year's directory for each Supervisor fallback group.")


def validate_service_eligibility_people(policy: WeeklyPolicy, active_ids) -> None:
    """Unarchived qualifications must belong to the current active directory."""
    known = frozenset(active_ids)
    if any(person not in known for post in policy.businesses if not post.archived and post.eligibility is not None
           for person in (*post.eligibility.included_ids, *post.eligibility.excluded_ids)):
        raise PolicySettingsError("Choose active people from this school year's directory for service eligibility.")


def validate_service_training_people(policy: WeeklyPolicy, active_ids, previous=None) -> None:
    previous_people = {(post.business, record.person_id) for post in previous.businesses
                       for record in post.training_records} if previous is not None else set()
    known = frozenset(active_ids)
    if any(record.person_id not in known and (post.business, record.person_id) not in previous_people
           for post in policy.businesses for record in post.training_records):
        raise PolicySettingsError("New training records must identify an active member in this school-year directory.")


def validate_service_assignment_people(policy: WeeklyPolicy, active_ids, previous=None) -> None:
    def links(config):
        return {(post.business, scope, person) for post in config.businesses if not post.archived
                for scope, order in post.allocation_orders for person in allocation_people(order)}
    changes = links(policy) - (links(previous) if previous is not None else set())
    if any(person not in active_ids for _, _, person in changes):
        raise PolicySettingsError("Choose fixed and rotation members from this school year's active directory.")


def copy_policy_sections(source: PolicyRevision, target_year: int, sections: tuple[str, ...]) -> PolicyCopyPreview:
    """Carry operational settings forward; people and duty history stay in their year."""
    _year(target_year)
    supported = {"posts", "locations", "calendar", "hours"}
    if (target_year <= source.year_start or type(sections) is not tuple or not sections
            or any(type(item) is not str or item not in supported for item in sections)
            or len(set(sections)) != len(sections)):
        raise PolicySettingsError("Select settings from an earlier school year.")
    result = []
    defaults = {post.business: post for post in default_weekly_policy().businesses}
    for previous in source.policy.businesses:
        default = defaults.get(previous.business)
        if default is None:
            if "posts" not in sections:
                continue
            # A new service's name and location are its operational definition;
            # there is no unrelated built-in service to use as its default.
            default = replace(previous, assist_owners=(), seat_display=(), eligibility=None)
        capacity = previous.capacity if "posts" in sections else default.capacity
        seats = tuple((index, label if "posts" in sections else None, room if "locations" in sections else None)
            for index, label, room in previous.seat_display if index <= capacity
            and (label and "posts" in sections or room and "locations" in sections))
        result.append(replace(default,
            capacity=capacity, display_name=previous.display_name if "posts" in sections else default.display_name,
            display_name_zh=previous.display_name_zh if "posts" in sections else default.display_name_zh,
            workload_weight=previous.workload_weight if "posts" in sections else default.workload_weight,
            allocation_orders=tuple((scope, order) for scope, order in previous.allocation_orders
                                    if not allocation_people(order)) if "posts" in sections else (),
            training_required=previous.training_required if "posts" in sections else default.training_required,
            training_records=(),
            eligibility=(replace(previous.eligibility, included_ids=(), excluded_ids=())
                         if "posts" in sections and previous.eligibility is not None else default.eligibility),
            room=previous.room if "locations" in sections else default.room,
            location_id=previous.location_id if "locations" in sections else None,
            archived=previous.archived,
            public_visible=previous.public_visible,
            enabled=False if previous.archived else previous.enabled if "calendar" in sections else default.enabled,
            open_weekdays=previous.open_weekdays if "calendar" in sections else default.open_weekdays,
            times=previous.times if "hours" in sections else default.times, seat_display=seats))
    order = source.policy.display_order if "posts" in sections else ()
    return PolicyCopyPreview(source.year_start, source.revision, target_year, tuple(sorted(sections)),
                             WeeklyPolicy(tuple(result), display_order=order,
                                          allocation=source.policy.allocation if "posts" in sections else None,
                                          locations=source.policy.locations if "locations" in sections else ()))


def policy_request_digest(
    operation: PolicyOperation, year_start: int, expected_revision: int, document: str,
) -> str:
    """Fingerprint validated intent and canonical document, including operation.

    Both command creation and durable receipt lookup use this exact encoding;
    lookup must never attach an existing but unrelated revision to a command.
    """
    payload = json.dumps(
        {"operation": operation, "year_start": year_start, "expected_revision": expected_revision, "policy": document},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PolicyRepository(Protocol):
    """Internal storage Seam; implementations must replay before checking CAS."""

    def read(self, year_start: int, revision: int | None = None) -> StoredPolicyRevision | None: ...

    def commit(
        self, year_start: int, expected_revision: int, document: str,
        command_id: str, request_digest: str, *, operation: PolicyOperation,
    ) -> StoredPolicyRevision: ...


def _encoded(policy: WeeklyPolicy) -> str:
    if not isinstance(policy, WeeklyPolicy) or type(policy.businesses) is not tuple:
        raise PolicySettingsError("Policy settings require a WeeklyPolicy with immutable business values.")
    try:
        posts = []
        for post in policy.businesses:
            if not isinstance(post, BusinessSettings) or not isinstance(post.times, DutyTimes):
                raise PolicySettingsError("Every policy business requires BusinessSettings and DutyTimes.")
            if not isinstance(post.times.opening, TimeWindow) or not isinstance(post.times.service, TimeWindow):
                raise PolicySettingsError("Policy hours require explicit TimeWindow values.")
            posts.append(replace(post, times=replace(
                post.times, opening=replace(post.times.opening), service=replace(post.times.service),
            )))
        # Validate the entire document before storage, even when a caller has
        # bypassed a frozen dataclass's constructor or supplied a subclass.
        # Re-encoding also fixes business/day order for command fingerprints.
        rotation = policy.supervisor_rotation
        if rotation is not None and not isinstance(rotation, SupervisorRotation):
            raise PolicySettingsError("Supervisor rotation requires validated typed settings.")
        validated = WeeklyPolicy(tuple(posts), replace(rotation) if rotation is not None else None,
                                 policy.display_order, replace(policy.allocation) if policy.allocation is not None else None,
                                 tuple(replace(location) for location in policy.locations))
        return encode_weekly_policy(decode_weekly_policy(encode_weekly_policy(validated)))
    except ConfigurationError as error:
        raise PolicySettingsError("The requested weekly policy is invalid.") from error


def _decoded(stored: StoredPolicyRevision) -> PolicyRevision:
    try:
        return PolicyRevision(stored.year_start, stored.revision, decode_weekly_policy(stored.document))
    except (ConfigurationError, PolicySettingsError) as error:
        raise PolicyStorageError("The stored policy revision is invalid.") from error


def _preview(current: PolicyRevision) -> ResetPreview:
    default = default_weekly_policy()
    builtins = {post.business for post in default.businesses}
    retained = {post.business: post for post in current.policy.businesses if post.archived}
    settings = {post.business: post for post in current.policy.businesses}
    target = replace(default, businesses=(*(retained.get(post.business, replace(post,
        public_visible=settings[post.business].public_visible, location_id=settings[post.business].location_id,
        training_required=settings[post.business].training_required, training_records=settings[post.business].training_records))
        for post in default.businesses), *(replace(post, enabled=False)
        for post in current.policy.businesses if post.business not in builtins)), display_order=current.policy.display_order,
        supervisor_rotation=current.policy.supervisor_rotation if BusinessId.ASSIST_IN_CHARGE in retained else None,
        locations=current.policy.locations)
    changes = []
    targets = {post.business: post for post in target.businesses}
    for before in current.policy.businesses:
        after = targets[before.business]
        for field, old, new in (
            ("room", before.room, after.room),
            ("capacity", before.capacity, after.capacity),
            ("enabled", before.enabled, after.enabled),
            ("archived", before.archived, after.archived),
            ("weekdays", before.open_weekdays, after.open_weekdays),
            ("opening", before.times.opening, after.times.opening),
            ("service", before.times.service, after.times.service),
            ("linked", before.times.linked, after.times.linked),
            ("assist_owners", before.assist_owners, after.assist_owners),
            ("display_name", before.display_name, after.display_name),
            ("display_name_zh", before.display_name_zh, after.display_name_zh),
            ("workload_weight", before.workload_weight, after.workload_weight),
            ("allocation_orders", before.allocation_orders, after.allocation_orders),
            ("eligibility", before.eligibility, after.eligibility),
            ("seat_display", before.seat_display, after.seat_display),
        ):
            if old != new:
                changes.append(PolicyChange(before.business, field, old, new))
    if current.policy.supervisor_rotation is not None and current.policy.supervisor_rotation != target.supervisor_rotation:
        if current.policy.supervisor_rotation.fallback_groups:
            changes.append(PolicyChange(BusinessId.ASSIST_IN_CHARGE, "fallback_groups",
                                        current.policy.supervisor_rotation.fallback_groups, ()))
        changes.append(PolicyChange(BusinessId.ASSIST_IN_CHARGE, "supervisor_rotation", True, False))
    if current.policy.allocation is not None:
        changes.append(PolicyChange(BusinessId.STUDY_ROOM, "allocation", current.policy.allocation, None))
    return ResetPreview(current.year_start, current.revision, tuple(changes), target)


class PolicySettings:
    def __init__(self, repository: PolicyRepository) -> None:
        self._repository = repository

    def initialize(self, year_start: int, *, command_id: str) -> PolicyRevision:
        return self._commit("initialize", year_start, 0, default_weekly_policy(), command_id)

    def initialize_configured(self, year_start: int, policy: WeeklyPolicy, *, command_id: str) -> PolicyRevision:
        return self._commit("initialize_configured", year_start, 0, policy, command_id)

    def current(self, year_start: int) -> PolicyRevision:
        _year(year_start)
        stored = self._repository.read(year_start)
        if stored is None:
            raise PolicyNotFound("No policy has been initialized for this school year.")
        return _decoded(stored)

    def revision(self, year_start: int, revision: int) -> PolicyRevision:
        _year(year_start)
        _revision(revision)
        stored = self._repository.read(year_start, revision)
        if stored is None:
            raise PolicyNotFound("The requested policy revision does not exist.")
        return _decoded(stored)

    def save(
        self, year_start: int, policy: WeeklyPolicy, *, expected_revision: int, command_id: str,
    ) -> PolicyRevision:
        _revision(expected_revision)
        return self._commit("save", year_start, expected_revision, policy, command_id)

    def preview_reset(self, year_start: int) -> ResetPreview:
        return _preview(self.current(year_start))

    def reset(self, preview: ResetPreview, *, command_id: str) -> PolicyRevision:
        if type(preview) is not ResetPreview:
            raise PolicySettingsError("Reset requires the explicitly reviewed ResetPreview.")
        preview = ResetPreview(preview.year_start, preview.expected_revision, preview.changes, preview.target_policy)
        # Read the immutable reviewed revision, not today's pointer: an exact
        # retry must reach the storage receipt even after this reset committed.
        expected = _preview(self.revision(preview.year_start, preview.expected_revision))
        if preview != expected or _encoded(preview.target_policy) != _encoded(expected.target_policy):
            raise PolicySettingsError("Reset preview no longer matches the reviewed policy and defaults.")
        return self._commit("reset", preview.year_start, preview.expected_revision, expected.target_policy, command_id)

    def _commit(
        self, operation: PolicyOperation, year_start: int, expected_revision: int,
        policy: WeeklyPolicy, command_id: str,
    ) -> PolicyRevision:
        _year(year_start)
        command_id = _command(command_id)
        if expected_revision >= _MAX_POLICY_REVISION:
            raise PolicySettingsError("Policy revision capacity is exhausted; no new revision can be saved.")
        document = _encoded(policy)
        digest = policy_request_digest(operation, year_start, expected_revision, document)
        stored = self._repository.commit(year_start, expected_revision, document, command_id, digest, operation=operation)
        return _decoded(stored)


class MemoryPolicyRepository:
    """Pure test Adapter; live Guest settings belong to the bounded workspace."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._revisions: dict[tuple[int, int], StoredPolicyRevision] = {}
        self._current: dict[int, int] = {}
        self._commands: dict[str, tuple[str, StoredPolicyRevision]] = {}

    def read(self, year_start: int, revision: int | None = None) -> StoredPolicyRevision | None:
        with self._lock:
            selected = self._current.get(year_start) if revision is None else revision
            return self._revisions.get((year_start, selected))

    def commit(
        self, year_start: int, expected_revision: int, document: str,
        command_id: str, request_digest: str, *, operation: PolicyOperation,
    ) -> StoredPolicyRevision:
        with self._lock:
            receipt = self._commands.get(command_id)
            if receipt is not None:
                if receipt[0] != request_digest:
                    raise PolicyCommandConflict("This command ID was already used for different policy work.")
                return receipt[1]
            if self._current.get(year_start, 0) != expected_revision:
                raise PolicyVersionConflict("The current policy changed; reload before saving.")
            stored = StoredPolicyRevision(year_start, expected_revision + 1, document)
            self._revisions[(year_start, stored.revision)] = stored
            self._current[year_start] = stored.revision
            self._commands[command_id] = (request_digest, stored)
            return stored
