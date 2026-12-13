"""Same-transaction intent projection at the public Session commit boundary.

Only command IDs explicitly completed by the workflow are considered. No scan of
historical notices, network call, callback consent or business-command execution.
"""
from collections import defaultdict
import hashlib
import json
from sqlalchemy import select, and_
from .models import (PersonNoticeRecord, MemberNotificationRecord, MemberAccountRecord, ExchangeEventRecord,
    ReciprocalEventRecord, OperationCommandRecord, AuditEventRecord)
from .notification_delivery_models import (NotificationOutboxRecord, NotificationDeliveryPolicyRecord, NotificationDeliveryPolicyHistoryRecord)
from .notification_delivery_exclusions import history_document
from roster_core.notification_delivery_policy import creation_policy, classify, canonical, digest, POLICY_AUDIT

PENDING = "notification_command_ids"
NEW_V2_MEMBER_APPLY_GUARD = "newV2_member_apply_guard"
NEW_HEAD_REGISTRATION_GUARD = "new_head_registration_guard"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def register(session, command_id):
    session.info.setdefault(PENDING, set()).add(command_id)


def enqueue_committed(session):
    """Existing Session listener; finish composed writes before a bound cutoff.

    The optional guards belong only to a new actual V10 member acceptance or
    a Head correction bound to a published duty's service start.
    Unrelated/legacy commands retain the original projection path unchanged.
    """
    guard = session.info.get(NEW_V2_MEMBER_APPLY_GUARD)
    head_guard = session.info.get(NEW_HEAD_REGISTRATION_GUARD)
    try:
        _enqueue_committed(session)
        if guard is not None or head_guard is not None:
            session.flush()
            if guard is not None:
                guard()
            if head_guard is not None:
                head_guard()
    finally:
        # A listener failure can close the Session without the ordinary
        # after_rollback callback. Never leave the single-use guard retained.
        session.info.pop(NEW_V2_MEMBER_APPLY_GUARD, None)
        session.info.pop(NEW_HEAD_REGISTRATION_GUARD, None)


def _enqueue_committed(session):
    commands = tuple(session.info.get(PENDING, ()))
    if not commands:
        return
    # Includes notices appended by composed after-recorded callbacks and child
    # commands. All rows and this projection still share the ONE transaction.
    session.flush()
    refs, times = defaultdict(set), {}
    for notice in session.scalars(select(PersonNoticeRecord).where(PersonNoticeRecord.command_id.in_(commands))):
        key = notice.command_id, notice.person_id
        refs[key].add(("person", notice.event_id, 1, notice.kind))
        times[key] = notice.created_at
    for scope, event, column in (("exchange", ExchangeEventRecord, ExchangeEventRecord.request_id),
                                  ("reciprocal", ReciprocalEventRecord, ReciprocalEventRecord.obligation_id)):
        query = select(MemberNotificationRecord, event.command_id, MemberAccountRecord.prefect_id).join(event,
            and_(column == MemberNotificationRecord.request_id, event.version == MemberNotificationRecord.version))
        query = query.join(MemberAccountRecord, MemberAccountRecord.id == MemberNotificationRecord.account_id).where(
            MemberNotificationRecord.scope == scope, event.command_id.in_(commands))
        for notice, command, person in session.execute(query):
            key = command, person
            refs[key].add((scope, notice.request_id, notice.version, notice.kind))
            times[key] = notice.created_at
    for (command, person), notices in refs.items():
        record = session.get(OperationCommandRecord, command)
        if record is None or record.status != "committed":
            raise RuntimeError("Notification intent requires the same transaction's committed command.")
        payload = encoded({"schema":"service-weave.delivery-intent/1", "eventId":command, "personId":person,
            "notices":[list(item) for item in sorted(notices)], "action":"open_private_inbox"})
        projections = [("synthetic", creation_policy(payload))]
        configured = session.info.get("notification_smtp_policy")
        if configured not in (None, "identity-notice-v1", "local-synthetic-smtp-v1"):
            raise ValueError("SMTP projection needs an explicit supported policy version.")
        classification = classify(payload)
        if (configured == "identity-notice-v1" and classification == "identity-informational"
                or configured == "local-synthetic-smtp-v1" and classification in ("duty", "mixed", "identity-informational")):
            projections.append(("smtp", configured))
        for channel, policy in projections:
            identity = hashlib.sha256(encoded([command, person, channel]).encode()).hexdigest()
            existing = session.get(NotificationOutboxRecord, identity)
            if existing is not None:
                if existing.payload != payload or existing.creation_policy != policy:
                    raise RuntimeError("A completed notification event cannot acquire different delivery content/policy.")
                continue
            row = NotificationOutboxRecord(id=identity, command_id=command, person_id=person, channel=channel,
                payload=payload, creation_policy=policy, status="pending", attempts=0, next_attempt_at=times[command, person])
            session.add(row)
            session.flush()
            value = append_policy(session, row, command=command, basis="creation", now=record.completed_at)
            # Projection shares the business transaction and never enables an old
            # synthetic intent, replays the business command or contacts a server.
            session.add(AuditEventRecord(event_type=POLICY_AUDIT, command_id=command, actor_subject=None,
                actor_mode=None, occurred_at=record.completed_at,
                metadata_json=canonical({"outboxId":identity,"documentDigest":digest(canonical(value))})))


def forget(session, *_):
    session.info.pop(PENDING, None)
    session.info.pop(NEW_V2_MEMBER_APPLY_GUARD, None)
    session.info.pop(NEW_HEAD_REGISTRATION_GUARD, None)


def append_policy(session, row, *, command, basis, now):
    current = session.get(NotificationDeliveryPolicyRecord, row.id)
    sequence, before = (0, False) if current is None else (current.sequence, current.excluded)
    value = history_document(row, sequence=sequence+1, command=command, basis=basis, before=before)
    raw = canonical(value)
    session.add(NotificationDeliveryPolicyHistoryRecord(outbox_id=row.id, sequence=sequence+1,
        command_id=command, document=raw, created_at=now))
    if current is None:
        session.add(NotificationDeliveryPolicyRecord(outbox_id=row.id, sequence=sequence+1, command_id=command,
            excluded=value["excludedAfter"], document_digest=digest(raw)))
    else:
        current.sequence, current.command_id = sequence+1, command
        current.excluded, current.document_digest = value["excludedAfter"], digest(raw)
    return value
