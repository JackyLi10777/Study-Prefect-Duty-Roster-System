"""Version-bound service deadlines; values are supplied by Head policy, not defaults."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def service_start(assignment, policy):
    return service_instant(assignment, policy.timezone, "serviceStart")


def service_instant(assignment, timezone_name, field):
    """One actual same-day snapshot endpoint; reject ambiguous local times."""
    if timezone_name is None:
        raise ValueError("NOT_CONFIGURED: timezone")
    if field not in {"serviceStart", "serviceEnd"}:
        raise ValueError("Choose an actual service endpoint.")
    local = datetime.combine(datetime.fromisoformat(assignment["date"]).date(), time.fromisoformat(assignment[field]))
    zone = ZoneInfo(timezone_name)
    instant = local.replace(tzinfo=zone)
    if (instant.utcoffset() != instant.replace(fold=1).utcoffset()
            or instant.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != local):
        raise ValueError("Service time needs explicit daylight-saving ambiguity resolution.")
    return instant.astimezone(timezone.utc).replace(tzinfo=None)


def window(assignments, policy, now):
    missing = policy.missing_for("exchange")
    if missing:
        raise ValueError("NOT_CONFIGURED: " + ", ".join(missing))
    if now.tzinfo is not None:
        raise ValueError("The workflow clock must provide naive UTC.")
    start = min(service_start(item, policy) for item in assignments)
    final = start - timedelta(minutes=policy.final_cutoff_minutes)
    ordinary = start - timedelta(minutes=policy.ordinary_cutoff_minutes)
    return {"finalCutoff": final, "ordinaryCutoff": ordinary, "closed": now >= final,
        "emergency": now >= ordinary,
        "review": "HEAD_REQUIRED" if now >= ordinary and policy.near_start == "EMERGENCY_HEAD_REVIEW" else policy.general_review}
