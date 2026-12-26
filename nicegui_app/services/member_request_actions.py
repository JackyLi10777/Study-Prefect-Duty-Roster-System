"""Shared stage presentation; domain writers retain all authorization checks."""


def request_actions(request, *, head=False):
    recheck = request.get("recheck")
    if request["status"] == "WAITING_RECIPIENT":
        closed = request.get("displayTime", {}).get("replyClosed")
        if closed == "timeout":
            return []
        if request["role"] == "recipient":
            return ["decline"] if closed or recheck else ["accept", "decline"]
        return ["withdraw"] if request["role"] == "applicant" else []
    if head and request["status"] == "WAITING_HEAD":
        return ["reject"] if recheck else ["approve", "reject"]
    if (not recheck and request["status"] == "AWAITING_PUBLICATION" and request["proposal"].get("kind") != "DRAFT_RECIPROCAL_RETURN"
            and request["role"] in {"applicant", "recipient"}):
        return ["apply"]
    return []
