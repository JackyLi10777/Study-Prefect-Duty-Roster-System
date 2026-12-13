"""Bounded delivery dispatch; never re-executes the committed business command.

The lease protects concurrent workers, not external exactly-once delivery.
Provider acceptance is not delivery proof. Unknown SMTP outcomes are held.
"""
from datetime import timedelta
import hashlib
import json
from threading import Lock
from uuid import uuid4
from sqlalchemy import select, func, or_, and_, text
from nicegui_app.persistence.models import (MemberAccountRecord, OperationCommandRecord, AuditEventRecord,
    LoginIdentityRecord, MemberEmailRecord, TeacherReaderRecord)
from nicegui_app.persistence.notification_delivery_models import NotificationOutboxRecord, NotificationAttemptRecord, NotificationDeliveryPolicyRecord
from nicegui_app.persistence.notification_delivery_exclusions import validate_history
from nicegui_app.persistence.notification_outbox import append_policy
from roster_core.command_identity import normalize_command_id
from roster_core.notification_delivery_policy import OPERATION, canonical, decode, digest, classify, normalize_selection
from nicegui_app.services.member_authorization import resolve_actor, has_verified_login
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.notification_smtp import (SmtpTlsConfig, SmtpTlsTransport,
    SmtpDeliveryFailure, SmtpDeliveryRejected, SmtpDeliveryUnknown)


class SyntheticTransport:
    """In-memory idempotent fake, intentionally no email addresses or network IO.

    Its deduplication is process-local. Durable attempt records do not turn this
    into a real provider or guarantee exactly-once delivery after restoration.
    """
    def __init__(self, *, failures=0):
        self.failures, self.accepted, self.calls = failures, {}, 0
        self._lock = Lock()

    def accept(self, key, payload):
        content = hashlib.sha256(payload.encode()).hexdigest()
        with self._lock:
            self.calls += 1
            if key in self.accepted:
                if self.accepted[key] != content:
                    raise ValueError("Synthetic delivery identity has different content.")
            elif self.failures:
                self.failures -= 1
                raise OSError("Synthetic transport unavailable.")
            else:
                self.accepted[key] = content
        return {"adapter":"synthetic", "acceptanceId":key, "payloadDigest":content,
            "accepted":True, "delivered":False}


SYNTHETIC_TRANSPORT = SyntheticTransport()


class NotificationDelivery:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def _actor(self, session):
        return resolve_actor(session, self.portal._guard(), system_admin=True, require_team=False)

    @staticmethod
    def _validate(session):
        try:
            session.flush()
            validate_history(lambda statement: session.execute(text(statement)))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as error:
            raise WorkflowConflictError("Delivery policy evidence needs recovery review.") from error

    @staticmethod
    def _policy_blocker(session, row):
        current = session.get(NotificationDeliveryPolicyRecord, row.id)
        if current is not None and current.excluded:
            return "durably_excluded"
        if row.creation_policy == "legacy" and classify(row.payload) != "identity-informational":
            return "historical_policy_review_required"
        return None

    def exclude_historical(self, items, *, command_id):
        """Monotonic exact selection; no enable/reversal or provider activation API."""
        command_id = normalize_command_id(command_id)
        selected = normalize_selection(items)
        def authorize(session):
            self._validate(session)
            actor = self._actor(session)
            previous = session.get(OperationCommandRecord, command_id)
            if previous is not None and previous.status == "committed":
                frozen = json.loads(previous.result_json).get("actorEvidence", {})
                if frozen.get("accountId") != actor.evidence()["accountId"] or frozen.get("personId") != actor.evidence()["personId"]:
                    raise PermissionError("The original exclusion belongs to a different bound account.")
        def perform(session):
            result = []
            for identity, payload_digest, sequence in selected:
                row = session.get(NotificationOutboxRecord, identity)
                current = session.get(NotificationDeliveryPolicyRecord, identity)
                actual_sequence = 0 if current is None else current.sequence
                if row is None or digest(row.payload) != payload_digest or sequence != actual_sequence:
                    raise WorkflowConflictError("The delivery selection changed; review it again.")
                if classify(row.payload) == "identity-informational":
                    raise WorkflowConflictError("Identity-only notices are outside historical duty exclusion.")
                value = append_policy(session, row, command=command_id, basis="administrator", now=self.workflow._now())
                result.append({"outboxId":identity,"payloadDigest":payload_digest,"previousSequence":sequence,
                    "sequence":value["sequence"],"classification":value["classification"]})
            return {"operation":OPERATION,"exclusions":result}
        def attest(session, receipt):
            # _command has just frozen this receipt and created its audit, in
            # the same uncommitted transaction. Bind the complete frozen actor
            # and result before either can become historical evidence.
            session.flush()
            record = session.get(OperationCommandRecord, command_id)
            audits = session.scalars(select(AuditEventRecord).where(
                AuditEventRecord.event_type == OPERATION, AuditEventRecord.command_id == command_id)).all()
            if (record is None or record.operation_type != OPERATION or record.status != "committed"
                    or record.result_json != canonical(receipt) or len(audits) != 1
                    or decode(audits[0].metadata_json) != {"commandId":command_id}):
                raise WorkflowConflictError("Exclusion receipt attestation is incomplete.")
            audits[0].metadata_json = canonical({"commandId":command_id,"receiptDigest":digest(record.result_json)})
            self._validate(session)
        return self.portal._observed_command(OPERATION, command_id, {"intents":selected}, perform,
            system_admin=True, authorize_before_claim=authorize,
            after_recorded=attest)

    @staticmethod
    def _recipient(session, row):
        # Accounts are never created to deliver notices. A disabled identity
        # retains its binding, but it is not an eligible delivery endpoint.
        return session.scalar(select(MemberAccountRecord).where(MemberAccountRecord.prefect_id == row.person_id,
            MemberAccountRecord.status == "active", has_verified_login()))

    @classmethod
    def _smtp_endpoint(cls, session, row, *, synthetic):
        account = cls._recipient(session, row)
        if account is None:
            return None
        if account.account_kind == "teacher_reader":
            from nicegui_app.services.teacher_readers import validate
            validate(session)
            authority = session.scalar(select(TeacherReaderRecord).where(
                TeacherReaderRecord.person_id == row.person_id, TeacherReaderRecord.account_id == account.id,
                TeacherReaderRecord.active.is_(True)))
            if authority is None:
                return None
            mailbox_subject = authority.mailbox_subject
            authority_data = {"kind":"teacher-reader", "id":authority.id, "version":authority.version,
                "commandId":authority.command_id, "email":authority.email, "subject":mailbox_subject}
        else:
            authority = session.get(MemberEmailRecord, row.person_id)
            if authority is None:
                return None
            mailbox_subject = authority.subject
            authority_data = {"kind":"member-email", "personId":row.person_id,
                "commandId":authority.command_id, "email":authority.email, "subject":mailbox_subject}
        identity = session.scalar(select(LoginIdentityRecord).where(
            LoginIdentityRecord.account_id == account.id, LoginIdentityRecord.email == authority.email,
            LoginIdentityRecord.mailbox_subject == mailbox_subject, LoginIdentityRecord.bound.is_(True),
            LoginIdentityRecord.enabled.is_(True), LoginIdentityRecord.verified_at.is_not(None)))
        if identity is None or not synthetic and identity.issuer == "synthetic":
            return None
        if account.account_kind == "teacher_reader" and identity.issuer != authority.issuer:
            return None
        return authority.email, {"accountId":account.id, "accountVersion":account.version,
            "identityId":identity.id, "identityVersion":identity.version,
            "authorityDigest":digest(canonical(authority_data)), "issuerDigest":digest(identity.issuer)}

    def _page_blocker(self, session, row):
        blocker = self._policy_blocker(session, row)
        if blocker:
            return blocker
        if row.status in ("unknown", "rejected"):
            return "smtp_result_review_required" if row.status == "unknown" else "smtp_rejection_review_required"
        if row.status == "accepted":
            return None
        if row.channel == "smtp":
            synthetic = row.creation_policy == "local-synthetic-smtp-v1"
            if self._smtp_endpoint(session, row, synthetic=synthetic) is None:
                return "no_authorized_verified_mailbox"
            return "smtp_configuration_required"
        return None if self._recipient(session, row) else "no_active_verified_account"

    def page(self, *, page=1, status=None, source_command=None, recipient_id=None):
        if status is not None and status not in ("pending", "leased", "retry", "accepted", "unknown", "rejected"):
            raise ValueError("Choose an existing delivery state.")
        filters = []
        if status is not None:
            filters.append(NotificationOutboxRecord.status == status)
        if recipient_id is not None:
            if type(recipient_id) is not str or not 1 <= len(recipient_id) <= 64:
                raise ValueError("Choose an exact recipient ID.")
            filters.append(NotificationOutboxRecord.person_id == recipient_id)
        if source_command is not None:
            filters.append(NotificationOutboxRecord.command_id == normalize_command_id(source_command))
        if type(page) is not int or not 1 <= page <= 2**31-1:
            raise ValueError("Choose an outbox page.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self._actor(session)
            self._validate(session)
            total = session.scalar(select(func.count()).select_from(NotificationOutboxRecord).where(*filters))
            pages = max(1, (total+19)//20)
            page = min(page, pages)
            rows = session.scalars(select(NotificationOutboxRecord).where(*filters).order_by(NotificationOutboxRecord.next_attempt_at,
                NotificationOutboxRecord.id).offset((page-1)*20).limit(20)).all()
            return {"adapter":"synthetic", "realAdapter":"EXPLICIT_CONFIGURATION_REQUIRED", "page":page, "pages":pages, "total":total,
                "items":[{"id":row.id, "eventId":row.command_id, "personId":row.person_id, "status":row.status,
                    "channel":row.channel,
                    "attempts":row.attempts, "nextAttemptAt":row.next_attempt_at.isoformat()+"Z",
                    "blocker":self._page_blocker(session, row),
                    "payloadDigest":digest(row.payload), "policySequence":(session.get(NotificationDeliveryPolicyRecord,row.id).sequence if session.get(NotificationDeliveryPolicyRecord,row.id) else 0),
                    "delivered":False} for row in rows]}

    def attempts_page(self, identity, *, page=1, through_attempt=None):
        from nicegui_app.persistence.notification_smtp_state import FAILURE_CODES
        if type(page) is not int or not 1 <= page <= 2**31-1:
            raise ValueError("Choose an attempt history page.")
        if through_attempt is not None and (type(through_attempt) is not int or not 0 <= through_attempt <= 2**63-1):
            raise ValueError("Choose a valid latest attempt to include.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self._actor(session)
            if type(identity) is not str or len(identity) != 64 or any(c not in "0123456789abcdef" for c in identity):
                raise ValueError("Choose an exact notification.")
            if session.scalar(select(NotificationOutboxRecord.id).where(NotificationOutboxRecord.id == identity)) is None:
                raise WorkflowConflictError("This notification is no longer available.")
            attempt = NotificationAttemptRecord
            target = attempt.outbox_id == identity
            latest = session.scalar(select(func.max(attempt.attempt)).where(target)) or 0
            through = latest if through_attempt is None else min(through_attempt, latest)
            visible = target, attempt.attempt <= through
            total = session.scalar(select(func.count()).select_from(attempt).where(*visible))
            pages = max(1, (total + 19) // 20)
            page = min(page, pages)
            rows = session.execute(select(attempt.attempt, attempt.started_at, attempt.finished_at, attempt.outcome,
                func.json_extract(attempt.receipt, "$.failureCode")).where(*visible)
                .order_by(attempt.attempt.desc()).offset((page - 1) * 20).limit(20))
            items = [dict(attempt=number, startedAt=start.isoformat() + "Z",
                          finishedAt=end.isoformat() + "Z" if end else None, outcome=outcome,
                          failureCode=code if code in FAILURE_CODES or code == "synthetic_transport_unavailable" else None)
                     for number, start, end, outcome, code in rows]
            return dict(outboxId=identity, page=page, pages=pages, total=total, items=items,
                        throughAttempt=through, latestAttempt=latest)

    def retry(self, identity, *, expected_attempts):
        if type(expected_attempts) is not int or expected_attempts < 1:
            raise ValueError("Review the exact failed attempt.")
        with self.workflow.maintenance.serialized_operation(), self.workflow._session() as session:
            self.workflow._begin_serialized_write(session)
            actor = self._actor(session)
            self.workflow._assert_business_write_admitted("notification_delivery_retry")
            self._validate(session)
            row = session.get(NotificationOutboxRecord, identity)
            if row is not None and self._policy_blocker(session, row):
                raise WorkflowConflictError("Excluded or unreviewed delivery cannot be retried.")
            if row is None or row.status != "retry" or row.attempts != expected_attempts:
                raise WorkflowConflictError("Delivery changed. Reload before retrying.")
            row.next_attempt_at = min(row.next_attempt_at, self.workflow._now())
            attempt = session.get(NotificationAttemptRecord, (row.id, row.attempts))
            receipt = json.loads(attempt.receipt or "{}")
            receipt.setdefault("manualRetry", {"actorEvidence":actor.evidence(), "at":self.workflow._now().isoformat()+"Z"})
            attempt.receipt = json.dumps(receipt, sort_keys=True)
            session.commit()
        return {"id":identity, "retryQueued":True, "businessOperationRepeated":False}

    def _claim(self, excluded, *, channel="synthetic", synthetic=False):
        with self.workflow.maintenance.serialized_operation(), self.workflow._session() as session:
            self.workflow._begin_serialized_write(session)
            actor = self._actor(session)
            self.workflow._assert_business_write_admitted("notification_delivery_attempt")
            self._validate(session)
            now = self.workflow._now()
            if channel == "smtp":
                from nicegui_app.services.notification_delivery_recovery import hold_smtp_claims
                hold_smtp_claims(session, now, expired_only=True)
            eligible = select(MemberAccountRecord.id).where(MemberAccountRecord.prefect_id == NotificationOutboxRecord.person_id,
                MemberAccountRecord.status == "active", has_verified_login()).exists()
            due = or_(and_(NotificationOutboxRecord.status.in_(("pending", "retry")), NotificationOutboxRecord.next_attempt_at <= now),
                and_(NotificationOutboxRecord.status == "leased", NotificationOutboxRecord.lease_until <= now))
            durable_exclusion = select(NotificationDeliveryPolicyRecord.outbox_id).where(
                NotificationDeliveryPolicyRecord.outbox_id == NotificationOutboxRecord.id,
                NotificationDeliveryPolicyRecord.excluded.is_(True)).correlate(NotificationOutboxRecord).exists()
            candidates = session.scalars(select(NotificationOutboxRecord).where(eligible, due, ~durable_exclusion,
                NotificationOutboxRecord.channel == channel,
                NotificationOutboxRecord.id.not_in(excluded)).order_by(NotificationOutboxRecord.next_attempt_at, NotificationOutboxRecord.id))
            row = next((item for item in candidates if self._policy_blocker(session, item) is None
                and (channel != "smtp" or (item.creation_policy == self.workflow.notification_smtp_policy
                    and self._smtp_endpoint(session, item, synthetic=synthetic) is not None))), None)
            if row is None:
                session.commit()  # includes expired SMTP holds, even with no next claim
                return None
            command = session.get(OperationCommandRecord, row.command_id)
            if command is None or command.status != "committed":
                raise WorkflowConflictError("Delivery has no committed business event.")
            recipient = self._recipient(session, row)
            if row.status == "leased":
                old = session.get(NotificationAttemptRecord, (row.id, row.attempts))
                old.outcome, old.finished_at = "lease_expired", now
            row.status, row.lease_id, row.lease_until = "leased", uuid4().hex, now+timedelta(minutes=2)
            row.attempts += 1
            evidence = {"actorEvidence":actor.evidence(), "recipientAccount":recipient.id,
                "recipientAccountVersion":recipient.version}
            claim = {"id":row.id, "lease":row.lease_id, "attempt":row.attempts, "payload":row.payload}
            if channel == "smtp":
                policy = session.get(NotificationDeliveryPolicyRecord, row.id)
                evidence.update({"smtpEndpoint":self._smtp_endpoint(session, row, synthetic=synthetic)[1],
                    "smtpMode":"local-synthetic" if synthetic else "production", "policySequence":policy.sequence})
                claim["smtpSynthetic"] = synthetic
            session.add(NotificationAttemptRecord(outbox_id=row.id, attempt=row.attempts, started_at=now, outcome="leased",
                receipt=json.dumps(evidence, sort_keys=True)))
            session.commit()
            return claim

    def _finish(self, claim, accepted, *, failure=None):
        with self.workflow.maintenance.serialized_operation(), self.workflow._session() as session:
            self.workflow._begin_serialized_write(session)
            self._actor(session)
            self.workflow._assert_business_write_admitted("notification_delivery_result")
            self._validate(session)
            row = session.get(NotificationOutboxRecord, claim["id"])
            if row is not None and row.channel == "synthetic" and self._policy_blocker(session, row):
                return "excluded"
            if row is None or row.status != "leased" or row.lease_id != claim["lease"] or row.attempts != claim["attempt"]:
                return "stale_lease"
            now = self.workflow._now()
            attempt = session.get(NotificationAttemptRecord, (row.id, row.attempts))
            evidence = json.loads(attempt.receipt)
            attempt.finished_at = now
            if row.channel == "smtp" and accepted is None and failure is None:
                failure = SmtpDeliveryUnknown("smtp_dispatch_result_unknown")
            if row.channel == "smtp" and accepted is not None and (
                    "smtpSendIntent" not in evidence or accepted.get("adapter") != "smtp-tls"
                    or accepted.get("payloadDigest") != digest(row.payload) or accepted.get("accepted") is not True
                    or accepted.get("delivered") is not False or accepted.get("exactlyOnce") is not False):
                accepted, failure = None, SmtpDeliveryUnknown("smtp_receipt_review_required")
            if accepted is not None:
                row.status, row.accepted_at, attempt.outcome = "accepted", now, "accepted"
                evidence["transport"] = accepted
            elif failure is not None and failure.outcome in ("unknown", "rejected"):
                row.status = attempt.outcome = failure.outcome
                evidence["failureCode"] = failure.code
            else:
                row.status, attempt.outcome = "retry", "retry"
                row.next_attempt_at = now+timedelta(seconds=min(3600, 30 * 2**min(row.attempts-1, 7)))
                # Never persist exception text, addresses, payloads or secrets.
                evidence["failureCode"] = failure.code if failure else "synthetic_transport_unavailable"
            if failure is not None and failure.cleanup_failure_code:
                evidence["cleanupFailureCode"] = failure.cleanup_failure_code
            row.lease_id = row.lease_until = None
            attempt.receipt = json.dumps(evidence, sort_keys=True)
            if row.channel == "smtp":
                self._validate(session)
            session.commit()
            return row.status

    def dispatch(self, *, limit=20, transport=None):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Dispatch 1–20 due synthetic intents.")
        transport = SYNTHETIC_TRANSPORT if transport is None else transport
        if type(transport) is not SyntheticTransport:
            raise ValueError("This entrypoint accepts only synthetic transport; SMTP uses dispatch_smtp.")
        results, excluded = [], []
        # This adapter is memory-only. One existing serialized-operation fence
        # linearizes final revalidation, synthetic acceptance and settlement
        # against exclusion/revocation/restore. No network call is introduced.
        with self.workflow.maintenance.operation():
            for _ in range(limit):
                with self.workflow.maintenance.serialized_operation():
                    claim = self._claim(excluded)
                    if claim is None:
                        break
                    excluded.append(claim["id"])
                    with self.workflow._session() as session:
                        self.workflow._begin_consistent_read(session)
                        self._actor(session)
                        self._validate(session)
                        row = session.get(NotificationOutboxRecord, claim["id"])
                        recipient = None if row is None else self._recipient(session, row)
                        attempt = session.get(NotificationAttemptRecord, (claim["id"], claim["attempt"]))
                        frozen = {} if attempt is None else json.loads(attempt.receipt)
                        allowed = (row is not None and self._policy_blocker(session, row) is None
                            and row.status == "leased" and row.lease_id == claim["lease"] and row.attempts == claim["attempt"]
                            and row.payload == claim["payload"] and recipient is not None
                            and frozen.get("recipientAccount") == recipient.id and frozen.get("recipientAccountVersion") == recipient.version)
                    if not allowed:
                        results.append({"id":claim["id"],"attempt":claim["attempt"],"status":"dispatch_refused"})
                        continue
                    try:
                        accepted = transport.accept(claim["id"], claim["payload"])
                    except Exception:
                        accepted = None
                    results.append({"id":claim["id"], "attempt":claim["attempt"], "status":self._finish(claim, accepted)})
        return {"adapter":"synthetic", "realAdapter":"EXPLICIT_CONFIGURATION_REQUIRED", "items":results,
            "delivered":False, "businessOperationRepeated":False}

    def _smtp_callback(self, claim, key, payload, *, mark):
        if key != claim["id"] or payload != claim["payload"]:
            raise SmtpDeliveryRejected("smtp_claim_changed")
        with self.workflow.maintenance.serialized_operation(), self.workflow._session() as session:
            if mark:
                self.workflow._begin_serialized_write(session)
            else:
                self.workflow._begin_consistent_read(session)
            actor = self._actor(session)
            self._validate(session)
            if not claim["smtpSynthetic"] and actor.identity.issuer == "synthetic":
                raise SmtpDeliveryRejected("smtp_authority_changed")
            row = session.get(NotificationOutboxRecord, claim["id"])
            attempt = session.get(NotificationAttemptRecord, (claim["id"], claim["attempt"]))
            if (row is None or attempt is None or row.channel != "smtp" or row.status != "leased"
                    or row.lease_id != claim["lease"] or row.attempts != claim["attempt"]
                    or row.payload != claim["payload"] or row.lease_until <= self.workflow._now()
                    or self._policy_blocker(session, row)
                    or row.creation_policy != self.workflow.notification_smtp_policy):
                raise SmtpDeliveryRejected("smtp_claim_changed")
            frozen = json.loads(attempt.receipt)
            endpoint = self._smtp_endpoint(session, row, synthetic=claim["smtpSynthetic"])
            policy = session.get(NotificationDeliveryPolicyRecord, row.id)
            if (endpoint is None or endpoint[1] != frozen.get("smtpEndpoint")
                    or actor.evidence() != frozen.get("actorEvidence") or policy is None
                    or frozen.get("policySequence") != policy.sequence
                    or frozen.get("smtpMode") != ("local-synthetic" if claim["smtpSynthetic"] else "production")):
                raise SmtpDeliveryRejected("smtp_authority_changed")
            if "smtpSendIntent" in frozen:
                raise SmtpDeliveryUnknown("smtp_send_intent_already_recorded")
            if mark:
                self.workflow._assert_business_write_admitted("notification_smtp_send_intent")
                frozen["smtpSendIntent"] = {"schema":"service-weave.smtp-send-intent/1",
                    "outboxId":row.id, "leaseId":claim["lease"], "attempt":claim["attempt"],
                    "payloadDigest":digest(row.payload), "policySequence":policy.sequence,
                    "actorDigest":digest(canonical(frozen["actorEvidence"])),
                    "endpointDigest":digest(canonical(endpoint[1])), "at":self.workflow._now().isoformat()+"Z"}
                attempt.receipt = json.dumps(frozen, sort_keys=True)
                session.commit()  # DATA is impossible until this commit returns
            return endpoint[0]

    def dispatch_smtp(self, config=None, *, limit=20, synthetic=False, client_factory=None, context_factory=None):
        """Explicit provider entrypoint; never called by the synthetic UI button.

        Local synthetic policy can target only numeric loopback. Production needs
        explicit informational policy, auth, live non-synthetic actor and mailbox.
        No environment/credential source is read and no provider is auto-enabled.
        """
        if type(limit) is not int or not 1 <= limit <= 20 or type(synthetic) is not bool:
            raise ValueError("Dispatch 1–20 due SMTP intents in an explicit mode.")
        if not synthetic and (client_factory is not None or context_factory is not None):
            raise WorkflowConflictError("Production SMTP refuses test client or trust factories.")
        policy = self.workflow.notification_smtp_policy
        if type(config) is not SmtpTlsConfig:
            raise WorkflowConflictError("SMTP configuration is required; nothing was claimed or sent.")
        if synthetic:
            if policy != "local-synthetic-smtp-v1" or config.host != "127.0.0.1":
                raise WorkflowConflictError("Synthetic SMTP requires its explicit policy and numeric loopback target.")
        elif policy != "identity-notice-v1" or config.username is None or config.password is None:
            raise WorkflowConflictError("Production SMTP needs explicit policy and configured authentication.")
        results, excluded = [], []
        with self.workflow.maintenance.operation():
            with self.workflow._session() as session:
                self.workflow._begin_consistent_read(session)
                actor = self._actor(session)
                if not synthetic and actor.identity.issuer == "synthetic":
                    raise PermissionError("Production SMTP requires a live provider-verified administrator.")
            for _ in range(limit):
                with self.workflow.maintenance.serialized_operation():
                    claim = self._claim(excluded, channel="smtp", synthetic=synthetic)
                    if claim is None:
                        break
                    excluded.append(claim["id"])
                    adapter = SmtpTlsTransport(config,
                        recipient_for=lambda key, payload:self._smtp_callback(claim, key, payload, mark=False),
                        before_data=lambda key, payload:self._smtp_callback(claim, key, payload, mark=True),
                        client_factory=client_factory, context_factory=context_factory)
                    try:
                        accepted, failure = adapter.accept(claim["id"], claim["payload"]), None
                    except SmtpDeliveryFailure as error:
                        accepted, failure = None, error
                    except Exception:
                        accepted, failure = None, SmtpDeliveryUnknown("smtp_dispatch_result_unknown")
                    results.append({"id":claim["id"], "attempt":claim["attempt"],
                        "status":self._finish(claim, accepted, failure=failure)})
        return {"adapter":"smtp-tls", "mode":"local-synthetic" if synthetic else "production",
            "items":results, "delivered":False, "businessOperationRepeated":False, "exactlyOnce":False}
