"""Presentation-only receipt binding for account and login-transfer commands."""
from roster_core.command_backup_policy import receipt_backup_valid
from copy import deepcopy


def _actor_after(review, *, account_id, login_id=None):
    actor = deepcopy(review["actorEvidence"])
    # These are the same Account/Login ORM rows resolved by _command.
    # Dated membership is a separate projection and must remain frozen.
    if actor["accountId"] == account_id:
        actor["accountVersion"] += 1
    if login_id is not None and actor["identityId"] == login_id:
        actor["identityVersion"] += 1
    return actor


def security_receipt_matches(result, attempt):
    try:
        review, payload = attempt["expected"]["review"], attempt["kwargs"]
        account_id, action = attempt["args"]
        if type(result) is not dict:
            return False
        selected = payload["login_id"] if action in {"enable_login", "disable_login"} else None
        changed_logins = review.get("sessionLoginIds")
        if changed_logins is not None:
            cutoff = result.get("sessionVerificationNotBefore")
            restored = bool(changed_logins) and action in {"resume", "enable_login", "confirm_head"}
            if result.get("sessionLoginIds") != changed_logins:
                return False
            if restored and (type(cutoff) is not int or not 0 < cutoff <= 253402300799):
                return False
            if not restored and cutoff is not None:
                return False
            if review["actorEvidence"]["identityId"] in changed_logins:
                selected = review["actorEvidence"]["identityId"]
        return (result.get("commandId") == payload["command_id"]
            and result.get("accountId") == account_id == review["accountId"]
            and result.get("action") == action == review["action"]
            and type(result.get("version")) is int and result["version"] == payload["expected_version"] + 1
            and payload["expected_version"] == review["version"]
            and result.get("verificationRequired") is (action == "add_login")
            and result.get("notificationRecorded") is True
            and result.get("actorEvidence") == _actor_after(review, account_id=account_id, login_id=selected)
            and type(result.get("replayed")) is bool and receipt_backup_valid(result))
    except (KeyError, TypeError, ValueError):
        return False


def transfer_receipt_matches(result, attempt):
    try:
        review, payload = attempt["expected"]["review"], attempt["kwargs"]
        login_id, target_id = attempt["args"]
        cancel = payload["cancel"]
        return (type(result) is dict and type(cancel) is bool
            and result.get("commandId") == payload["command_id"]
            and result.get("loginId") == login_id == review["loginId"]
            and result.get("sourceAccountId") == review["source"]["id"]
            and result.get("targetAccountId") == target_id == review["destination"]["id"]
            and result.get("status") == ("cancelled" if cancel else "pending")
            and result.get("verificationRequired") is (not cancel)
            and result.get("notificationRecorded") is True and result.get("loginRemainsDisabled") is True
            and type(result.get("verificationNotBefore")) is int
            and 0 < result["verificationNotBefore"] <= 253402300799
            and result.get("actorEvidence") == _actor_after(review, account_id=review["source"]["id"], login_id=login_id)
            and type(result.get("replayed")) is bool and receipt_backup_valid(result))
    except (KeyError, TypeError, ValueError):
        return False
