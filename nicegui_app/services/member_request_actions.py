"""Shared stage presentation; domain writers retain all authorization checks."""


def request_actions(request, *, head=False):
    if request["status"] == "WAITING_RECIPIENT":
        closed = request.get("displayTime", {}).get("replyClosed")
        if closed == "timeout":
            return []
        if request["role"] == "recipient":
            return ["decline"] if closed else ["accept", "decline"]
        return ["withdraw"] if request["role"] == "applicant" else []
    if head and request["status"] == "WAITING_HEAD":
        return ["approve", "reject"]
    if (request["status"] == "AWAITING_PUBLICATION" and request["proposal"].get("kind") != "DRAFT_RECIPROCAL_RETURN"
            and request["role"] in {"applicant", "recipient"}):
        return ["apply"]
    return []
