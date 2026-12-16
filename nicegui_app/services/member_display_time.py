"""Display-only school time. Never rewrite a deadline or proposal digest."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def exchange_deadlines(zone, request, stop=None):
    """Keep receipt timestamps intact. Only pending replies can have an earlier cutoff."""
    reply, final = request["replyDeadline"], request["effectiveFinalDeadline"]
    if request["status"] == "WAITING_RECIPIENT":
        # All three are stored UTC instants in the same seconds-only ISO format.
        reply = min((value for value in (reply, final, stop) if value), default=None)
    display = school_deadlines(zone, reply=reply, final=final)
    if reply != request["replyDeadline"]:
        display["replyCutoffUtc"] = reply
    return display


def school_deadlines(zone, *, reply, final):
    def local(value):
        if not zone or not value:
            return None
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return instant.astimezone(ZoneInfo(zone)).isoformat()
    return {"timezone": zone or None, "reply": local(reply), "final": local(final)}
