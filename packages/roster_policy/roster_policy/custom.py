"""A custom document kind reuses an explicit weekly or CP rule profile."""
from dataclasses import dataclass
from datetime import date

from .configurable import (
    ConfigurationError, WeeklyPolicy, CpPolicy, ScheduleExceptions, _dates, _compile,
)


@dataclass(frozen=True)
class CustomSchedule:
    title: str
    start: date
    end: date
    dates: tuple[date, ...]
    unavailability: tuple[tuple[str, date], ...] = ()

    def __post_init__(self):
        if (type(self.title) is not str or not self.title.strip() or len(self.title) > 80
                or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF or char in "\u0085\u2028\u2029" for char in self.title)):
            raise ConfigurationError("A custom roster requires a single-line title of up to 80 characters.")
        if type(self.start) is not date or type(self.end) is not date or self.start > self.end:
            raise ConfigurationError("Select an increasing custom date range.")
        dates = _dates(self.dates)
        if not dates or any(day < self.start or day > self.end for day in dates):
            raise ConfigurationError("Select actual dates within the custom period.")
        object.__setattr__(self,"title",self.title.strip())
        object.__setattr__(self,"dates",dates)
        if (type(self.unavailability) is not tuple or any(type(pair) is not tuple or len(pair) != 2
                or type(pair[0]) is not str or not pair[0] or type(pair[1]) is not date or pair[1] not in dates
                for pair in self.unavailability) or len(set(self.unavailability)) != len(self.unavailability)):
            raise ConfigurationError("Custom unavailability requires unique person/date pairs within the selected dates.")
        object.__setattr__(self, "unavailability", tuple(sorted(self.unavailability)))


def compile_custom(policy, custom, *, year_start, exceptions=ScheduleExceptions(), closed_services=frozenset()):
    if not isinstance(custom,CustomSchedule) or not isinstance(policy,(WeeklyPolicy,CpPolicy)):
        raise ConfigurationError("Select a custom schedule and explicit weekly or CP rules.")
    if type(year_start) is not int or not 1 <= year_start <= 9998:
        raise ConfigurationError("Select a supported school year.")
    if not date(year_start,9,1) <= custom.start <= custom.end <= date(year_start+1,8,31):
        raise ConfigurationError("Keep the custom period within the selected school year.")
    # Rule mode remains authoritative for qualification/fairness/occupancy.
    # The document/list kind is custom; no third fairness system is invented.
    return _compile(policy, custom.dates, exceptions, closed_services=closed_services)


def custom_payload(value):
    return {"title":value.title,"period":[value.start.isoformat(),value.end.isoformat()],
            "dates":[day.isoformat() for day in value.dates],
            "unavailability": [[person, day.isoformat()] for person, day in value.unavailability]}


def decode_custom(value):
    if type(value) is not dict or set(value) != {"title","period","dates","unavailability"}:
        raise ConfigurationError("Invalid custom settings fields.")
    if type(value["period"]) is not list or len(value["period"]) != 2 or type(value["dates"]) is not list:
        raise ConfigurationError("Invalid custom dates.")
    result = CustomSchedule(value["title"],date.fromisoformat(value["period"][0]),
        date.fromisoformat(value["period"][1]),tuple(date.fromisoformat(day) for day in value["dates"]),
        tuple((person, date.fromisoformat(day)) for person, day in value["unavailability"]))
    if custom_payload(result) != value:
        raise ConfigurationError("Custom settings require canonical values.")
    return result
