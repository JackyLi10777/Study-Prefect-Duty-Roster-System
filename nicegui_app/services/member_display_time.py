"""Display-only school time. Never rewrite a deadline or proposal digest."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def school_deadlines(zone, *, reply, final):
    def local(value):
        if not zone or not value:
            return None
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return instant.astimezone(ZoneInfo(zone)).isoformat()
    return {"timezone": zone or None, "reply": local(reply), "final": local(final)}
