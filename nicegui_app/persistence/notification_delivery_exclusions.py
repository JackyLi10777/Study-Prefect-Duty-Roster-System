"""Read-only command/audit/history proof of monotonic delivery exclusions.

Independent anchors expose omitted rows, downgraded policies and changed frozen
intent. They do not protect against coordinated rewriting of every DB anchor.
"""
from collections import defaultdict
from datetime import datetime
import sqlite3
from roster_core.command_identity import operation_fingerprint
from roster_core.notification_delivery_policy import (
    OPERATION, POLICY_AUDIT, POLICIES, canonical, decode, digest, intent, classify, normalize_selection)

FIELDS = {"schema", "outboxId", "eventId", "personId", "payloadDigest", "creationPolicy", "sequence",
    "commandId", "basis", "classification", "excludedBefore", "excludedAfter"}
ACTOR_FIELDS = {"accountId", "accountVersion", "personId", "identityId", "identityVersion",
    "membershipId", "membershipVersion", "globalGrantVersion"}


def history_document(row, *, sequence, command, basis, before):
    return {"schema":"service-weave.delivery-policy/1", "outboxId":row.id, "eventId":row.command_id,
        "personId":row.person_id, "payloadDigest":digest(row.payload), "creationPolicy":row.creation_policy,
        "sequence":sequence, "commandId":command, "basis":basis, "classification":classify(row.payload),
        "excludedBefore":before, "excludedAfter":basis == "administrator" or row.creation_policy == "internal-only-v1"}


def _json(raw):
    value = decode(raw)
    if type(value) is not dict or canonical(value) != raw:
        raise ValueError("Invalid canonical delivery proof.")
    return value


def _integer(value, minimum=1):
    return type(value) is int and minimum <= value <= 2**63-1


def _time(value):
    if type(value) is not str:
        raise ValueError("Missing delivery proof timestamp.")
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is not None:
        raise ValueError("Expected persisted naive UTC.")
    return moment


def _actor(value):
    if (type(value) is not dict or set(value) != ACTOR_FIELDS
            or any(type(value[k]) is not str or not value[k] for k in ("accountId", "personId", "identityId"))
            or any(not _integer(value[k]) for k in ("accountVersion", "identityVersion", "globalGrantVersion"))
            or (value["membershipId"] is None) != (value["membershipVersion"] is None)
            or value["membershipId"] is not None and (type(value["membershipId"]) is not str or not value["membershipId"]
                or not _integer(value["membershipVersion"]))):
        raise ValueError("Invalid frozen administrator evidence.")


def validate_history(execute):
    """Caller supplies a consistent snapshot; pending current command is ignored."""
    from .notification_smtp_state import validate_smtp_state
    validate_smtp_state(execute)
    commands = {row[0]: row for row in execute("SELECT command_id,operation_type,request_fingerprint,status,result_json,created_at,completed_at FROM operation_commands")}
    explicit = {key:row for key,row in commands.items() if row[1] == OPERATION and row[3] == "committed"}
    audits, creation_audits = {}, {}
    for event, command, subject, mode, raw in execute(
            "SELECT event_type,command_id,actor_subject,actor_mode,metadata_json FROM audit_events WHERE event_type IN ('notification_delivery_excluded','notification_delivery_policy_recorded')"):
        meta = decode(raw)
        if event == OPERATION:
            if (command not in explicit or command in audits or type(subject) is not str or not subject or mode != "member"
                    or type(meta) is not dict or set(meta) != {"commandId", "receiptDigest"}
                    or meta["commandId"] != command or meta["receiptDigest"] != digest(explicit[command][4])):
                raise ValueError("Invalid delivery exclusion authority audit.")
            audits[command] = subject
        else:
            if (type(meta) is not dict or set(meta) != {"outboxId", "documentDigest"} or type(meta["outboxId"]) is not str
                    or meta["outboxId"] in creation_audits or command not in commands or commands[command][3] != "committed"
                    or subject is not None or mode is not None):
                raise ValueError("Invalid delivery creation-policy audit.")
            creation_audits[meta["outboxId"]] = command, meta["documentDigest"]
    if set(audits) != set(explicit):
        raise ValueError("Incomplete delivery command/audit anchors.")
    outbox = {}
    for identity, command, person, channel, payload, policy in execute("SELECT id,command_id,person_id,channel,payload,creation_policy FROM notification_outbox"):
        value = intent(payload)
        if (policy not in POLICIES or channel not in ("synthetic", "smtp")
                or policy == "local-synthetic-smtp-v1" and channel != "smtp"
                or channel == "smtp" and policy not in ("identity-notice-v1", "local-synthetic-smtp-v1")
                or value["eventId"] != command or value["personId"] != person
                or identity != digest(canonical([command, person, channel])) or identity in outbox
                or command not in commands or commands[command][3] != "committed"):
            raise ValueError("Invalid delivery event/owner binding.")
        outbox[identity] = (command, person, digest(payload), policy, classify(payload))
    histories, groups, observed_creation = {}, defaultdict(list), set()
    for identity, sequence, command, raw, created in execute(
            "SELECT outbox_id,sequence,command_id,document,created_at FROM notification_delivery_policy_history ORDER BY outbox_id,sequence"):
        if identity not in outbox or not _integer(sequence) or sequence != histories.get(identity, (0, False, None, None))[0]+1:
            raise ValueError("Missing or reordered delivery history.")
        value = _json(raw)
        event, person, payload_digest, policy, classification = outbox[identity]
        before = histories.get(identity, (0, False, None, None))[1]
        if (set(value) != FIELDS or value["schema"] != "service-weave.delivery-policy/1"
                or canonical({k:value[k] for k in ("outboxId", "eventId", "personId", "payloadDigest", "creationPolicy", "sequence", "commandId", "classification")}) !=
                    canonical(dict(outboxId=identity,eventId=event,personId=person,payloadDigest=payload_digest,creationPolicy=policy,sequence=sequence,commandId=command,classification=classification))
                or type(value["excludedBefore"]) is not bool or value["excludedBefore"] != before
                or type(value["excludedAfter"]) is not bool):
            raise ValueError("Delivery history differs from its frozen intent.")
        _time(created)
        if value["basis"] == "creation":
            if (sequence != 1 or policy == "legacy" or command != event or before
                    or value["excludedAfter"] != (policy == "internal-only-v1")
                    or policy == "identity-notice-v1" and classification != "identity-informational"
                    or policy == "local-synthetic-smtp-v1" and classification not in ("duty", "mixed", "identity-informational")
                    or policy == "internal-only-v1" and classification == "identity-informational"
                    or creation_audits.get(identity) != (command,digest(raw))):
                raise ValueError("Unattested or downgraded creation policy.")
            observed_creation.add(identity)
        elif value["basis"] == "administrator":
            if command not in explicit or classification == "identity-informational" or not value["excludedAfter"]:
                raise ValueError("Invalid historical exclusion selection.")
            groups[command].append(value)
        else:
            raise ValueError("Unknown delivery policy writer.")
        histories[identity] = sequence, value["excludedAfter"], command, digest(raw)
    expected_creation = {key for key,row in outbox.items() if row[3] != "legacy"}
    if observed_creation != expected_creation or set(creation_audits) != expected_creation or set(groups) != set(explicit):
        raise ValueError("Whole delivery policy history is absent or orphaned.")
    current = {}
    for identity, sequence, command, excluded, document_digest in execute(
            "SELECT outbox_id,sequence,command_id,excluded,document_digest FROM notification_delivery_policy"):
        if identity in current or not _integer(sequence) or type(excluded) is not int or excluded not in (0,1):
            raise ValueError("Invalid delivery policy pointer.")
        current[identity] = sequence, bool(excluded), command, document_digest
    if current != histories:
        raise ValueError("Delivery current pointers do not equal the complete history.")
    for command, rows in groups.items():
        record = explicit[command]
        _time(record[5]); _time(record[6])
        receipt = _json(record[4])
        if set(receipt) != {"operation", "exclusions", "actorEvidence"} or receipt["operation"] != OPERATION:
            raise ValueError("Invalid exclusion receipt shape.")
        _actor(receipt["actorEvidence"])
        selected = normalize_selection([dict(outboxId=row["outboxId"],payloadDigest=row["payloadDigest"],sequence=row["sequence"]-1) for row in rows])
        if operation_fingerprint(OPERATION, {"intents":selected,"actor":audits[command]}) != record[2]:
            raise ValueError("Exclusion fingerprint does not match frozen selection.")
        expected = [dict(outboxId=row["outboxId"],payloadDigest=row["payloadDigest"],previousSequence=row["sequence"]-1,
            sequence=row["sequence"],classification=row["classification"]) for row in sorted(rows,key=lambda r:r["outboxId"])]
        if canonical(receipt["exclusions"]) != canonical(expected):
            raise ValueError("Exclusion receipt/history selection differs.")


def delivery_exclusions_are_valid(connection):
    try:
        validate_history(connection.execute)
        return True
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return False
