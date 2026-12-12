"""Permanent availability intent. Pending reductions are never solver inputs."""
from dataclasses import dataclass

from roster_policy import SchoolDay


def ordered_weekdays(values) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple, set, frozenset)):
        raise ValueError("Provide a collection of supported weekdays.")
    if any(type(day) is not str or day not in SchoolDay.__members__ for day in values):
        raise ValueError("Availability contains an unsupported weekday.")
    if len(set(values)) != len(values):
        raise ValueError("Availability contains duplicate weekdays.")
    return tuple(sorted(values, key=lambda day: int(SchoolDay[day])))


def rebase_weekday_intent(original, desired, current) -> tuple[str, ...]:
    """Suggest a three-way merge for explicit review, never silently save it."""
    base, local, remote = (set(ordered_weekdays(values)) for values in (original, desired, current))
    return ordered_weekdays((remote | (local - base)) - (base - local))


@dataclass(frozen=True)
class AvailabilityDelta:
    added: tuple[str, ...]
    removals: tuple[str, ...]
    effective_while_pending: tuple[str, ...]

    @classmethod
    def between(cls, effective, desired):
        current, target = set(ordered_weekdays(effective)), set(ordered_weekdays(desired))
        return cls(ordered_weekdays(target - current), ordered_weekdays(current - target),
            ordered_weekdays(current | target))

    @staticmethod
    def approved(current, requested_removals):
        return ordered_weekdays(set(ordered_weekdays(current)) - set(ordered_weekdays(requested_removals)))
