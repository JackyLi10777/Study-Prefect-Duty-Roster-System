"""Data-only validation of the SMTP send-intent/settlement frontier."""
from datetime import datetime
import re
from roster_core.notification_delivery_policy import canonical, decode, digest


_HEX = re.compile(r"[0-9a-f]{64}\Z")
_LEASE = re.compile(r"[0-9a-f]{32}\Z")
_STAGES = ("ehlo", "starttls", "authentication", "mail", "recipient", "data", "data_command", "submission")
FAILURE_CODES = frozenset(
    "smtp_" + stage + "_" + suffix for stage in _STAGES
    for suffix in ("temporary", "rejected", "unexpected_reply")) | frozenset({
    "smtp_data_result_unknown", "smtp_submission_unavailable", "tls_certificate_rejected",
    "tls_verification_required", "starttls_required", "smtp_transport_configuration_error",
    "recipient_resolution_unavailable", "invalid_mailbox", "invalid_delivery_identity",
    "invalid_delivery_payload", "smtp_claim_changed", "smtp_authority_changed",
    "smtp_send_intent_already_recorded", "smtp_dispatch_result_unknown", "smtp_receipt_review_required",
    "smtp_expired_claim_unknown", "smtp_startup_claim_unknown", "smtp_restore_result_unknown"})


def _time(value):
    moment = value if type(value) is datetime else datetime.fromisoformat(value)
    if moment.tzinfo is not None:
        raise ValueError("Expected persisted naive UTC SMTP time.")
    return moment


def _positive(value):
    return type(value) is int and 1 <= value <= 2**63-1


def _hex(value):
    return type(value) is str and bool(_HEX.fullmatch(value))


def validate_smtp_rows(rows, attempts):
    """Accept detached model dictionaries or read-only SQL projection rows."""
    smtp = {row["id"]:row for row in rows if row["channel"] == "smtp"}
    grouped = {key:[] for key in smtp}
    for attempt in attempts:
        if attempt["outbox_id"] in grouped:
            grouped[attempt["outbox_id"]].append(attempt)
    for identity, row in smtp.items():
        history = sorted(grouped[identity], key=lambda item:item["attempt"])
        if (type(row["attempts"]) is not int or row["attempts"] < 0 or len(history) != row["attempts"]
                or any(item["attempt"] != index for index,item in enumerate(history,1))
                or row["status"] not in ("pending", "leased", "retry", "accepted", "unknown", "rejected")
                or row["creation_policy"] not in ("identity-notice-v1", "local-synthetic-smtp-v1")):
            raise ValueError("SMTP row/attempt sequence is incomplete.")
        if row["status"] == "pending":
            if history or row["lease_id"] is not None or row["lease_until"] is not None or row["accepted_at"] is not None:
                raise ValueError("SMTP pending intent has unexpected transmission history.")
            continue
        if not history:
            raise ValueError("SMTP result has no attempt.")
        for attempt in history:
            _time(attempt["started_at"])
            receipt = decode(attempt["receipt"])
            if type(receipt) is not dict:
                raise ValueError("Missing frozen SMTP attempt evidence.")
            endpoint = receipt.get("smtpEndpoint")
            actor = receipt.get("actorEvidence")
            if (type(endpoint) is not dict or set(endpoint) != {"accountId", "accountVersion", "identityId", "identityVersion", "authorityDigest", "issuerDigest"}
                    or any(type(endpoint.get(key)) is not str or not endpoint[key] for key in ("accountId", "identityId"))
                    or not _positive(endpoint.get("accountVersion")) or not _positive(endpoint.get("identityVersion"))
                    or not _hex(endpoint.get("authorityDigest")) or not _hex(endpoint.get("issuerDigest"))
                    or type(actor) is not dict or set(actor) != {"accountId", "accountVersion", "personId", "identityId", "identityVersion", "membershipId", "membershipVersion", "globalGrantVersion"}
                    or type(actor.get("accountId")) is not str or not actor["accountId"]
                    or type(actor.get("identityId")) is not str
                    or not _positive(actor.get("accountVersion")) or not _positive(actor.get("identityVersion"))
                    or not _positive(actor.get("globalGrantVersion"))
                    or receipt.get("recipientAccount") != endpoint["accountId"]
                    or receipt.get("recipientAccountVersion") != endpoint["accountVersion"]
                    or not _positive(receipt.get("policySequence"))
                    or receipt.get("smtpMode") != ("local-synthetic" if row["creation_policy"] == "local-synthetic-smtp-v1" else "production")
                    or receipt.get("smtpMode") == "production" and endpoint["issuerDigest"] == digest("synthetic")):
                raise ValueError("Invalid frozen SMTP actor/recipient authority.")
            marker = receipt.get("smtpSendIntent")
            if marker is not None:
                if (type(marker) is not dict or set(marker) != {"schema", "outboxId", "leaseId", "attempt", "payloadDigest", "policySequence", "actorDigest", "endpointDigest", "at"}
                        or marker["schema"] != "service-weave.smtp-send-intent/1"
                        or marker["outboxId"] != identity or marker["attempt"] != attempt["attempt"]
                        or type(marker["leaseId"]) is not str or not _LEASE.fullmatch(marker["leaseId"])
                        or marker["payloadDigest"] != digest(row["payload"])
                        or marker["policySequence"] != receipt["policySequence"]
                        or marker["actorDigest"] != digest(canonical(actor))
                        or marker["endpointDigest"] != digest(canonical(endpoint))
                        or type(marker["at"]) is not str or not marker["at"].endswith("Z")):
                    raise ValueError("SMTP send-intent marker differs from the exact frozen attempt.")
                _time(marker["at"][:-1])
            outcome = attempt["outcome"]
            if outcome == "leased":
                if attempt is not history[-1] or attempt["finished_at"] is not None:
                    raise ValueError("Historical SMTP lease was not reconciled.")
            elif outcome in ("accepted", "retry", "unknown", "rejected"):
                _time(attempt["finished_at"])
                if outcome in ("accepted", "unknown", "rejected") and attempt is not history[-1]:
                    raise ValueError("A protected SMTP outcome was retried.")
                if outcome == "accepted":
                    transport = receipt.get("transport")
                    expected_id = "<" + digest(identity + ":" + digest(row["payload"])) + "@service-weave.invalid>"
                    if (marker is None or type(transport) is not dict
                            or not {"adapter", "acceptanceId", "messageId", "payloadDigest", "accepted", "delivered", "exactlyOnce"}.issubset(transport)
                            or set(transport) - {"adapter", "acceptanceId", "messageId", "payloadDigest", "accepted", "delivered", "exactlyOnce", "cleanupFailureCode"}
                            or transport.get("cleanupFailureCode") not in (None,"smtp_socket_close_failed")
                            or transport.get("adapter") != "smtp-tls"
                            or transport.get("payloadDigest") != digest(row["payload"])
                            or transport.get("messageId") != expected_id or transport.get("acceptanceId") != expected_id
                            or transport.get("accepted") is not True or transport.get("delivered") is not False
                            or transport.get("exactlyOnce") is not False):
                        raise ValueError("SMTP acceptance lacks its durable send intent/receipt.")
                elif receipt.get("failureCode") not in FAILURE_CODES:
                    raise ValueError("SMTP result has no fixed safe failure code.")
            else:
                raise ValueError("Unknown SMTP attempt outcome.")
            if receipt.get("cleanupFailureCode") not in (None, "smtp_socket_close_failed"):
                raise ValueError("Unknown SMTP resource cleanup result.")
        latest = history[-1]
        if latest["outcome"] != row["status"]:
            raise ValueError("SMTP outbox/result frontier differs.")
        if row["status"] == "leased":
            if type(row["lease_id"]) is not str or not _LEASE.fullmatch(row["lease_id"]):
                raise ValueError("Missing SMTP lease identity.")
            _time(row["lease_until"])
            marker = decode(latest["receipt"]).get("smtpSendIntent")
            if marker is not None and marker["leaseId"] != row["lease_id"]:
                raise ValueError("SMTP marker belongs to another lease.")
        elif row["lease_id"] is not None or row["lease_until"] is not None:
            raise ValueError("Finished SMTP result retains a lease.")
        if row["status"] == "accepted":
            _time(row["accepted_at"])
        elif row["accepted_at"] is not None:
            raise ValueError("Nonaccepted SMTP result has an acceptance timestamp.")


def validate_smtp_state(execute):
    # Retained pure-policy fixtures intentionally contain only the six policy
    # columns and no attempts table; synthetic-only validation needs neither.
    if not list(execute("SELECT id FROM notification_outbox WHERE channel='smtp' LIMIT 1")):
        return
    columns = ("id", "channel", "payload", "creation_policy", "status", "attempts", "lease_id", "lease_until", "accepted_at")
    rows = [dict(zip(columns,row)) for row in execute(
        "SELECT id,channel,payload,creation_policy,status,attempts,lease_id,lease_until,accepted_at "
        "FROM notification_outbox WHERE channel='smtp'")]
    if not rows:
        return
    fields = ("outbox_id", "attempt", "started_at", "finished_at", "outcome", "receipt")
    attempts = [dict(zip(fields,row)) for row in execute(
        "SELECT a.outbox_id,a.attempt,a.started_at,a.finished_at,a.outcome,a.receipt "
        "FROM notification_attempts a JOIN notification_outbox o ON o.id=a.outbox_id WHERE o.channel='smtp'")]
    validate_smtp_rows(rows, attempts)
