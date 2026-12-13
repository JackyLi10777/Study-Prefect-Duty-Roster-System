"""Explicit, bounded future-return terms; never a future assignment or attendance."""
from dataclasses import dataclass
from datetime import date
from roster_policy.configurable import parse_business_id, is_business_id, CustomBusinessId
from roster_policy.configurable import BusinessId, TimeWindow


@dataclass(frozen=True)
class ReturnTerms:
    start: date
    end: date
    posts: tuple[BusinessId | CustomBusinessId, ...]
    service: TimeWindow
    consent_mode: str

    def __post_init__(self):
        if type(self.start) is not date or type(self.end) is not date or self.end < self.start:
            raise ValueError("Choose an ordered, inclusive return-date range.")
        if (type(self.posts) is not tuple or not 1 <= len(self.posts) <= 20
                or any(not is_business_id(post) for post in self.posts) or len(set(self.posts)) != len(self.posts)):
            raise ValueError("Choose distinct explicit return posts.")
        if type(self.service) is not TimeWindow or self.consent_mode not in {"AGREED_BOUNDS", "EXACT_CONFIRMATION", "BOUNDS_AND_EXACT"}:
            raise ValueError("Return terms need a service window and explicit consent mode.")

    def value(self):
        return {"startDate": self.start.isoformat(), "endDate": self.end.isoformat(),
            "posts": sorted(post.value for post in self.posts), "serviceStart": self.service.start,
            "serviceEnd": self.service.end, "consentMode": self.consent_mode}

    def permits(self, assignment):
        """Scope only: caller must still obtain consent/eligibility/effectiveness."""
        return (self.start <= date.fromisoformat(assignment["date"]) <= self.end
            and parse_business_id(assignment["post"]) in self.posts
            and self.service.start <= assignment["serviceStart"] < assignment["serviceEnd"] <= self.service.end)


def parse_terms(value, *, consent_mode):
    if type(value) is not dict or set(value) != {"startDate", "endDate", "posts", "serviceStart", "serviceEnd"}:
        raise ValueError("Provide exact return dates, posts and a same-day service window.")
    if type(value["posts"]) not in (list, tuple):
        raise ValueError("Select return posts explicitly.")
    for key in ("startDate", "endDate"):
        if type(value[key]) is not str or date.fromisoformat(value[key]).isoformat() != value[key]:
            raise ValueError("Return dates must use YYYY-MM-DD.")
    return ReturnTerms(date.fromisoformat(value["startDate"]), date.fromisoformat(value["endDate"]),
        tuple(parse_business_id(item) for item in value["posts"]), TimeWindow(value["serviceStart"], value["serviceEnd"]), consent_mode)
