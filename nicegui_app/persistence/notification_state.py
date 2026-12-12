"""Candidate only: read-only, bidirectional proof of private inbox state history."""
from collections import defaultdict
from datetime import datetime
import json
import sqlite3

from roster_core.command_identity import operation_fingerprint
from roster_core.notification_state import normalize_selection, public_state, transition, validate_state

READ_OPERATION = "member_notifications_read"
STATE_OPERATION = "member_notifications_state_changed"
OPERATIONS = (READ_OPERATION, STATE_OPERATION)
INITIAL = {"stateVersion": 0, "readAt": None, "archivedAt": None}
COMMAND_QUERY = ("SELECT command_id,operation_type,request_fingerprint,status,result_json,created_at,completed_at "
    "FROM operation_commands WHERE status='committed' AND operation_type IN ('member_notifications_read','member_notifications_state_changed')")
AUDIT_QUERY = ("SELECT event_type,command_id,actor_subject,actor_mode,metadata_json FROM audit_events "
    "WHERE event_type IN ('member_notifications_read','member_notifications_state_changed')")
HISTORY_QUERY = ("SELECT id,owner_kind,owner_id,scope,request_id,version,sequence,command_id,document,created_at "
    "FROM notification_state_history ORDER BY owner_kind,owner_id,scope,request_id,version,sequence")
MEMBER_QUERY = "SELECT account_id,scope,request_id,version,state_version,read_at,archived_at FROM member_notifications"
PERSON_QUERY = "SELECT person_id,event_id,state_version,read_at,archived_at FROM person_notices"
FIELDS = {"schema", "ownerKind", "ownerId", "scope", "requestId", "version", "sequence",
          "commandId", "operation", "action", "format", "before", "after"}
ACTOR_FIELDS = {"accountId", "accountVersion", "personId", "identityId", "identityVersion",
                "membershipId", "membershipVersion", "globalGrantVersion"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def document(raw, *, canonical_required=True):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate notification-state field.")
            value[key] = item
        return value
    def invalid(_):
        raise ValueError("Non-finite notification-state value.")
    if type(raw) is not str:
        raise ValueError("Expected stored notification-state JSON.")
    value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    if type(value) is not dict or canonical_required and canonical(value) != raw:
        raise ValueError("Invalid canonical notification-state document.")
    return value


def _text(value):
    return type(value) is str and bool(value) and value.strip() == value


def _positive(value):
    return type(value) is int and 1 <= value <= 2**63 - 1


def _time(raw):
    """SQLite DateTime is naive UTC; history stores explicit full-precision UTC."""
    if raw is None:
        return None
    if type(raw) is not str:
        raise ValueError("Invalid stored notification timestamp.")
    value = datetime.fromisoformat(raw)
    if value.tzinfo is not None or raw not in {
            value.isoformat(sep=" ", timespec="microseconds"), value.isoformat(sep=" ", timespec="seconds")}:
        raise ValueError("Invalid stored notification timestamp.")
    return value.isoformat(timespec="microseconds") + "Z"


def _actor(value):
    if (type(value) is not dict or set(value) != ACTOR_FIELDS
            or any(not _text(value[key]) for key in ("accountId", "personId", "identityId"))
            or any(not _positive(value[key]) for key in ("accountVersion", "identityVersion"))
            or (value["membershipId"] is None) != (value["membershipVersion"] is None)
            or value["membershipId"] is not None and
                (not _text(value["membershipId"]) or not _positive(value["membershipVersion"]))
            or value["globalGrantVersion"] is not None and not _positive(value["globalGrantVersion"])):
        raise ValueError("Invalid frozen notification actor.")
    return value


def validate_history(execute):
    """Validate committed rows, immutable receipts and current projections.

    The caller owns a consistent read transaction. Independent command/audit
    anchors expose omitted rows and no-op tails; this is not a signature against
    coordinated rewriting of every database anchor and all retained backups.
    """
    commands = {}
    for identity, operation, fingerprint, status, receipt, created, completed in execute(COMMAND_QUERY):
        if (not _text(identity) or identity in commands or operation not in OPERATIONS
                or status != "committed" or _time(created) is None or _time(completed) is None):
            raise ValueError("Invalid notification command anchor.")
        result = document(receipt)
        commands[identity] = (operation, fingerprint, result)
    audits = {}
    for operation, identity, subject, mode, raw in execute(AUDIT_QUERY):
        if (identity not in commands or identity in audits or operation != commands[identity][0]
                or not _text(subject) or mode != "member"
                or document(raw, canonical_required=False) != {"commandId": identity}):
            raise ValueError("Invalid notification audit anchor.")
        audits[identity] = subject
    if set(audits) != set(commands):
        raise ValueError("Notification command/audit history is incomplete.")

    current = {}
    for owner, scope, request, version, state_version, read_at, archived_at in execute(MEMBER_QUERY):
        key = ("account", owner, scope, request, version)
        if (scope not in ("exchange", "reciprocal") or not _text(owner) or not _text(request)
                or not _positive(version) or key in current):
            raise ValueError("Invalid account-owned notification reference.")
        current[key] = validate_state({"stateVersion": state_version,
            "readAt": _time(read_at), "archivedAt": _time(archived_at)})
    for owner, event, state_version, read_at, archived_at in execute(PERSON_QUERY):
        key = ("person", owner, "person", event, 1)
        if (not _text(owner) or type(event) is not str or len(event) != 64
                or any(c not in "0123456789abcdef" for c in event) or key in current):
            raise ValueError("Invalid person-owned notification reference.")
        current[key] = validate_state({"stateVersion": state_version,
            "readAt": _time(read_at), "archivedAt": _time(archived_at)})

    histories, groups, ids = {}, defaultdict(list), set()
    for identity, owner_kind, owner, scope, request, version, sequence, command, raw, created in execute(HISTORY_QUERY):
        key = owner_kind, owner, scope, request, version
        if (not _positive(identity) or identity in ids or key not in current or command not in commands
                or not _positive(sequence) or sequence != histories.get(key, (0, INITIAL))[0] + 1):
            raise ValueError("Missing, orphaned or reordered notification-state history.")
        ids.add(identity)
        value = document(raw)
        if (set(value) != FIELDS or value["schema"] != "service-weave.notification-state/1"
                or any(value[field] != expected or type(value[field]) is not type(expected) for field, expected in (
                    ("ownerKind", owner_kind), ("ownerId", owner), ("scope", scope), ("requestId", request),
                    ("version", version), ("sequence", sequence), ("commandId", command)))
                or value["operation"] != commands[command][0] or value["format"] not in ("legacy", "versioned")):
            raise ValueError("Notification history reference differs from its frozen document.")
        before, after = validate_state(value["before"]), validate_state(value["after"])
        if before != histories.get(key, (0, INITIAL))[1]:
            raise ValueError("Broken notification-state transition chain.")
        now = _time(created)
        if now is None or after != transition(before, value["action"], now):
            raise ValueError("Invalid notification-state transition.")
        if (value["operation"] == READ_OPERATION and value["action"] != "read"
                or value["operation"] == STATE_OPERATION and value["action"] not in ("unread", "archive", "restore")
                or value["format"] == "legacy" and (value["operation"] != READ_OPERATION
                    or before["readAt"] is None and before["stateVersion"] != 0)):
            raise ValueError("Invalid notification action or legacy initialization boundary.")
        actor = _actor(commands[command][2].get("actorEvidence"))
        if owner != actor["personId" if owner_kind == "person" else "accountId"]:
            raise ValueError("Notification state belongs to a different frozen owner.")
        groups[command].append(value)
        histories[key] = sequence, after
    if set(groups) != set(commands):
        raise ValueError("Notification command/state history is incomplete.")
    for key, state in current.items():
        if state != histories.get(key, (0, INITIAL))[1]:
            raise ValueError("Notification state projection differs from its complete history.")

    for command, rows in groups.items():
        operation, fingerprint, receipt = commands[command]
        formats = {row["format"] for row in rows}
        actions = {row["action"] for row in rows}
        if len(formats) != 1 or len(actions) != 1 or not 1 <= len(rows) <= 20:
            raise ValueError("Mixed or unbounded notification command selection.")
        legacy, action = rows[0]["format"] == "legacy", rows[0]["action"]
        selected = [(row["scope"], row["requestId"], row["version"]) for row in rows]
        if len(set(selected)) != len(selected):
            raise ValueError("Duplicate notification command selection.")
        payload = {"notifications": sorted(selected if legacy else [
            (*key, row["before"]["stateVersion"]) for key, row in zip(selected, rows)]), "actor": audits[command]}
        normalized = normalize_selection([dict(scope=key[0], requestId=key[1], version=key[2],
            **({} if legacy else {"stateVersion": row["before"]["stateVersion"]}))
            for key, row in zip(selected, rows)], require_versioned=not legacy)
        if normalized != payload["notifications"]:
            raise ValueError("Noncanonical historical notification selection.")
        if operation == STATE_OPERATION:
            payload["action"] = action
        if operation_fingerprint(operation, payload) != fingerprint:
            raise ValueError("Notification command fingerprint differs from frozen intent.")
        changed = sum(row["before"] != row["after"] for row in rows)
        required = {"actorEvidence", "notifications", "markedRead"} if legacy else {
            "actorEvidence", "notifications", "operation", "action", "changed"} | ({"markedRead"} if action == "read" else set())
        if set(receipt) != required:
            raise ValueError("Notification receipt shape differs from its frozen format.")
        if legacy or action == "read":
            if type(receipt["markedRead"]) is not int or receipt["markedRead"] != changed:
                raise ValueError("Invalid historical marked-read count.")
        if not legacy and (receipt["operation"] != operation or receipt["action"] != action
                or type(receipt["changed"]) is not int or receipt["changed"] != changed):
            raise ValueError("Invalid historical state-change receipt.")
        expected = {}
        for key, row in zip(selected, rows):
            result = {"scope": key[0], "requestId": key[1], "version": key[2]}
            state = public_state(row["after"])
            result.update({"readAt": state["readAt"]} if legacy else state)
            expected[key] = result
        if type(receipt["notifications"]) is not list or len(receipt["notifications"]) != len(expected):
            raise ValueError("Incomplete historical notification receipt.")
        actual = {}
        for item in receipt["notifications"]:
            fields = {"scope", "requestId", "version", "readAt"} if legacy else {
                "scope", "requestId", "version", "stateVersion", "readAt", "archivedAt"}
            if type(item) is not dict or set(item) != fields or not _positive(item["version"]):
                raise ValueError("Malformed historical notification receipt item.")
            key = item["scope"], item["requestId"], item["version"]
            if key in actual or key not in expected or canonical(item) != canonical(expected[key]):
                raise ValueError("Historical notification receipt differs from frozen after-state.")
            actual[key] = item
        if set(actual) != set(expected):
            raise ValueError("Historical notification selection is incomplete.")


def notification_state_is_valid(connection):
    """Readiness/backup wrapper; never repairs or mutates malformed evidence."""
    try:
        validate_history(connection.execute)
        return True
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return False
