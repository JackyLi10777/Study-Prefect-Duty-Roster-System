"""Durable external-share outbox operations.

The public viewer is an external system, so its response can be lost after it
has already accepted a share.  These operations persist the exact encrypted
delivery envelope before network I/O and bind it to the published roster
version and a canonical content digest.  A retry therefore replays the same
share rather than creating a second one.
"""

from __future__ import annotations

import re
from roster_core.publication import PublicationId
from roster_core.schedule_draft import draft_kind

from nicegui_app.services.workflow_dependencies import (
    datetime,
    ExternalShareOutboxRecord,
    MaintenanceModeError,
    OperationCommandRecord,
    Session,
    WorkflowConflictError,
    WorkflowError,
    WorkflowMaintenanceError,
    json,
    select,
)


_CONTENT_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_SHARE_ID = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_OUTBOX_OPERATION = "external_share_create"


class ExternalShareOutboxMixin:
    """Persistence boundary for replay-safe public roster deliveries."""

    @staticmethod
    def _share_reference(identity):
        if isinstance(identity, PublicationId):
            return identity.value, {"publication_id": identity.value, "roster_week_id": None}, ExternalShareOutboxRecord.publication_id
        raise WorkflowError("Use a published roster identity, not a draft or untyped identifier.")

    def _share_source_state(self, session, identity):
        self._share_reference(identity)
        value = self._read_publication(session, identity)
        if draft_kind(value.plan) != "weekly":
            raise WorkflowError("Only regular publications use the public viewer.")
        return value.status, value.version

    def _share_is_current(self, session, outbox):
        # Keep old/unknown share IDs revocable, but never resume delivering
        # envelopes from a retired numeric-week source.
        if not outbox.publication_id:
            return False
        identity = PublicationId(outbox.publication_id)
        return self._share_source_state(session, identity) == ("published", outbox.roster_version)

    def _queue_obsolete_external_share_revocations(
        self,
        session: Session,
        *,
        roster_week_id: PublicationId,
        current_version: int | None,
        invalidated_by: str,
        now: datetime,
    ) -> list[str]:
        """Queue every possibly delivered obsolete Viewer snapshot for revocation.

        A failed gateway response does not prove that the Worker rejected the
        create request. Pending and delivering rows therefore use the same
        durable revocation path as confirmed deliveries. The queued envelope
        and decryption key are erased as soon as a roster change invalidates
        them; revocation remains retryable by stable share ID.
        """

        reference, _, column = self._share_reference(roster_week_id)
        share_rows = session.scalars(
            select(ExternalShareOutboxRecord)
            .where(column == reference)
            .order_by(ExternalShareOutboxRecord.id)
        ).all()
        share_ids_to_revoke: list[str] = []
        for share in share_rows:
            if current_version is not None and share.roster_version >= current_version:
                continue
            if share.status == "revoked":
                continue
            share.status = "revocation_pending"
            share.error = None
            share.updated_at = now
            share_ids_to_revoke.append(share.share_id)

            command = session.get(OperationCommandRecord, share.command_id)
            if command is not None and command.status == "pending":
                command.status = "committed"
                command.result_json = json.dumps(
                    {
                        "status": "revocation_pending",
                        "invalidatedBy": invalidated_by,
                        "receipt": {
                            "shareId": share.share_id,
                            "rosterWeekId": share.publication_id or share.roster_week_id,
                            "rosterVersion": share.roster_version,
                        },
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                command.completed_at = now
        return share_ids_to_revoke

    def queue_external_share(
        self,
        *,
        command_id: str,
        roster_week_id: PublicationId,
        roster_version: int,
        content_digest: str,
        share_id: str,
        delivery_payload: dict[str, object],
        share_key: str,
        receipt_metadata: dict[str, object],
    ) -> dict[str, object]:
        """Persist an exact delivery envelope before contacting the gateway."""
        import os
        from nicegui_app.release_access import require_public_share_creation
        require_public_share_creation(os.environ)
        reference, source_columns, _ = self._share_reference(roster_week_id)
        operation_id = self._operation_command_id(_OUTBOX_OPERATION, command_id)
        if type(roster_version) is not int or roster_version <= 0:
            raise WorkflowError("The public share roster reference is invalid.")
        if not _CONTENT_DIGEST.fullmatch(content_digest):
            raise WorkflowError("The public share content digest is invalid.")
        if not _SHARE_ID.fullmatch(share_id):
            raise WorkflowError("The public share identifier is invalid.")
        if not share_key or len(share_key) > 128:
            raise WorkflowError("The public share key is invalid.")
        if str(delivery_payload.get("shareId") or "") != share_id:
            raise WorkflowError("The public share delivery envelope is invalid.")

        fingerprint_payload = {
            "rosterWeekId": reference,
            "rosterVersion": roster_version,
            "contentDigest": content_digest,
            "expiresAt": receipt_metadata.get("expiresAt"),
        }
        request_fingerprint = self._operation_fingerprint(
            _OUTBOX_OPERATION,
            fingerprint_payload,
        )
        now = self._now()
        queued_receipt = {
            "status": "pending",
            "deliveryPayload": delivery_payload,
            "shareKey": share_key,
            "receipt": receipt_metadata,
        }

        try:
            with self.maintenance.serialized_operation():
                self._assert_business_write_admitted("queue_external_share")
                with self._session() as session:
                    self._begin_serialized_write(session)
                    existing_command = session.get(OperationCommandRecord, operation_id)
                    if existing_command is not None:
                        if (
                            existing_command.operation_type != _OUTBOX_OPERATION
                            or existing_command.request_fingerprint != request_fingerprint
                        ):
                            raise WorkflowConflictError(
                                "This public-share command was already used for different content."
                            )
                        outbox = session.scalar(
                            select(ExternalShareOutboxRecord).where(
                                ExternalShareOutboxRecord.command_id == operation_id
                            )
                        )
                        if outbox is None:
                            raise WorkflowError("The saved public-share outbox receipt is missing.")
                        saved = self._decode_share_command(existing_command.result_json)
                        return {
                            **saved,
                            "commandId": operation_id,
                            "outboxStatus": outbox.status,
                            "attempts": outbox.attempts,
                        }

                    status, version = self._share_source_state(session, roster_week_id)
                    if status != "published":
                        raise WorkflowError("Only a published roster can be shared externally.")
                    if version != roster_version:
                        raise WorkflowConflictError(
                            "The published roster changed before sharing. Reload it and create a new link."
                        )

                    command = OperationCommandRecord(
                        command_id=operation_id,
                        backup_policy_version=self._new_command_backup_policy_version(),
                        operation_type=_OUTBOX_OPERATION,
                        request_fingerprint=request_fingerprint,
                        status="pending",
                        result_json=json.dumps(
                            queued_receipt,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        created_at=now,
                        completed_at=None,
                    )
                    session.add(command)
                    session.flush()
                    session.add(
                        ExternalShareOutboxRecord(
                            command_id=operation_id,
                            share_id=share_id,
                            **source_columns,
                            roster_version=roster_version,
                            content_digest=content_digest,
                            status="pending",
                            attempts=0,
                            error=None,
                            created_at=now,
                            updated_at=now,
                            delivered_at=None,
                        )
                    )
                    self._audit(
                        session,
                        "external_share_queued",
                        source_columns["roster_week_id"],
                        {
                            "shareIdSuffix": share_id[-8:],
                            "rosterVersion": roster_version,
                            "contentDigest": content_digest,
                        },
                    )
                    session.commit()
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

        return {
            **queued_receipt,
            "commandId": operation_id,
            "outboxStatus": "pending",
            "attempts": 0,
        }

    def retryable_external_share_command(
        self,
        *,
        roster_week_id: PublicationId,
        roster_version: int,
        content_digest: str,
        expires_at: str,
    ) -> str | None:
        """Find the newest undelivered envelope for the same immutable share."""

        if not _CONTENT_DIGEST.fullmatch(content_digest):
            raise WorkflowError("The public share content digest is invalid.")
        reference, _, column = self._share_reference(roster_week_id)
        with self._session() as session:
            candidates = session.execute(
                select(ExternalShareOutboxRecord, OperationCommandRecord)
                .join(
                    OperationCommandRecord,
                    OperationCommandRecord.command_id == ExternalShareOutboxRecord.command_id,
                )
                .where(
                    column == reference,
                    ExternalShareOutboxRecord.roster_version == roster_version,
                    ExternalShareOutboxRecord.content_digest == content_digest,
                    ExternalShareOutboxRecord.status.in_(("pending", "delivering")),
                    OperationCommandRecord.status == "pending",
                )
                .order_by(ExternalShareOutboxRecord.id.desc())
                .limit(16)
            ).all()
            for outbox, command in candidates:
                saved = self._decode_share_command(command.result_json)
                receipt = saved.get("receipt")
                if isinstance(receipt, dict) and str(receipt.get("expiresAt") or "") == expires_at:
                    return outbox.command_id
        return None

    def begin_external_share_delivery(self, command_id: str) -> dict[str, object]:
        """Claim one attempt and return the exact previously queued envelope."""
        import os
        from nicegui_app.release_access import require_public_share_creation
        require_public_share_creation(os.environ)
        operation_id = self._operation_command_id(_OUTBOX_OPERATION, command_id)
        try:
            with self.maintenance.serialized_operation():
                self._assert_business_write_admitted("begin_external_share_delivery")
                with self._session() as session:
                    self._begin_serialized_write(session)
                    command = session.get(OperationCommandRecord, operation_id)
                    outbox = session.scalar(
                        select(ExternalShareOutboxRecord).where(
                            ExternalShareOutboxRecord.command_id == operation_id
                        )
                    )
                    if command is None or outbox is None:
                        raise WorkflowError("The public-share outbox receipt was not found.")
                    if (
                        not self._share_is_current(session, outbox)
                        or outbox.status in ("cancelled", "revocation_pending", "revoked")
                    ):
                        raise WorkflowConflictError(
                            "This roster share is no longer current and cannot be delivered."
                        )
                    saved = self._decode_share_command(command.result_json)
                    if command.status == "committed" or outbox.status == "delivered":
                        return {
                            **saved,
                            "commandId": operation_id,
                            "outboxStatus": "delivered",
                            "attempts": outbox.attempts,
                        }
                    if saved.get("status") != "pending":
                        raise WorkflowError("The saved public-share delivery envelope is invalid.")
                    outbox.status = "delivering"
                    outbox.attempts += 1
                    outbox.error = None
                    outbox.updated_at = self._now()
                    session.commit()
                    return {
                        **saved,
                        "commandId": operation_id,
                        "outboxStatus": "delivering",
                        "attempts": outbox.attempts,
                    }
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

    def complete_external_share_delivery(
        self,
        command_id: str,
        *,
        delivered_receipt: dict[str, object],
    ) -> dict[str, object]:
        """Mark delivery once and erase the locally queued decryption key."""

        operation_id = self._operation_command_id(_OUTBOX_OPERATION, command_id)
        now = self._now()
        try:
            with self.maintenance.serialized_operation():
                with self._session() as session:
                    self._begin_serialized_write(session)
                    command = session.get(OperationCommandRecord, operation_id)
                    outbox = session.scalar(
                        select(ExternalShareOutboxRecord).where(
                            ExternalShareOutboxRecord.command_id == operation_id
                        )
                    )
                    if command is None or outbox is None:
                        raise WorkflowError("The public-share outbox receipt was not found.")
                    if str(delivered_receipt.get("shareId") or "") != outbox.share_id:
                        raise WorkflowConflictError(
                            "The public viewer returned a different share identifier."
                        )
                    if command.status == "committed" and outbox.status == "delivered":
                        return self._decode_share_command(command.result_json)
                    if (
                        not self._share_is_current(session, outbox)
                        or outbox.status != "delivering"
                    ):
                        raise WorkflowConflictError(
                            "This roster was changed or withdrawn before share delivery completed."
                        )

                    durable_receipt = {
                        "status": "delivered",
                        "receipt": {
                            key: value
                            for key, value in delivered_receipt.items()
                            if key != "shareUrl"
                        },
                    }
                    command.status = "committed"
                    command.result_json = json.dumps(
                        durable_receipt,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    command.completed_at = now
                    outbox.status = "delivered"
                    outbox.error = None
                    outbox.updated_at = now
                    outbox.delivered_at = now
                    self._audit(
                        session,
                        "external_share_delivered",
                        outbox.roster_week_id,
                        {
                            "shareIdSuffix": outbox.share_id[-8:],
                            "rosterVersion": outbox.roster_version,
                            "contentDigest": outbox.content_digest,
                            "attempts": outbox.attempts,
                        },
                    )
                    session.commit()
                    return durable_receipt
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

    def fail_external_share_delivery(self, command_id: str, *, error_code: str) -> None:
        """Return a failed attempt to pending so the exact envelope can retry."""

        operation_id = self._operation_command_id(_OUTBOX_OPERATION, command_id)
        safe_error = (error_code or "delivery_failed").strip()[:160]
        try:
            with self.maintenance.serialized_operation():
                with self._session() as session:
                    self._begin_serialized_write(session)
                    outbox = session.scalar(
                        select(ExternalShareOutboxRecord).where(
                            ExternalShareOutboxRecord.command_id == operation_id
                        )
                    )
                    if outbox is None:
                        raise WorkflowError("The public-share outbox receipt was not found.")
                    if outbox.status not in {"pending", "delivering"}:
                        session.rollback()
                        return
                    outbox.status = "pending"
                    outbox.error = safe_error
                    outbox.updated_at = self._now()
                    session.commit()
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

    def external_share_outbox(self, command_id: str) -> dict[str, object] | None:
        """Return privacy-bounded diagnostics without ciphertext or key material."""

        operation_id = self._operation_command_id(_OUTBOX_OPERATION, command_id)
        with self._session() as session:
            outbox = session.scalar(
                select(ExternalShareOutboxRecord).where(
                    ExternalShareOutboxRecord.command_id == operation_id
                )
            )
            if outbox is None:
                return None
            return {
                "commandId": outbox.command_id,
                "shareIdSuffix": outbox.share_id[-8:],
                "rosterWeekId": outbox.publication_id or outbox.roster_week_id,
                "rosterVersion": outbox.roster_version,
                "contentDigest": outbox.content_digest,
                "status": outbox.status,
                "attempts": outbox.attempts,
                "error": outbox.error,
                "deliveredAt": outbox.delivered_at,
            }

    def external_share_sources(self, share_ids: tuple[str, ...]) -> dict[str, int | str]:
        """Map gateway metadata to exact local sources, never guess by week date."""
        if type(share_ids) is not tuple or len(share_ids) > 256 or any(type(value) is not str or not _SHARE_ID.fullmatch(value) for value in share_ids):
            raise WorkflowError("Invalid share metadata batch.")
        with self._session() as session:
            rows = session.scalars(select(ExternalShareOutboxRecord).where(ExternalShareOutboxRecord.share_id.in_(share_ids)))
            return {row.share_id: row.publication_id or row.roster_week_id for row in rows}

    def pending_external_share_revocations(
        self,
        *,
        limit: int = 64,
        source: int | PublicationId | None = None,
    ) -> list[dict[str, object]]:
        """Return durable revocation work without exposing roster content."""

        if type(limit) is not int or limit < 1 or limit > 256:
            raise WorkflowError("Share revocation batch size must be between 1 and 256.")

        statement = select(ExternalShareOutboxRecord).where(ExternalShareOutboxRecord.status == "revocation_pending")
        if source is not None:
            reference, _, column = self._share_reference(source)
            statement = statement.where(column == reference)
        with self._session() as session:
            rows = session.scalars(
                statement
                .order_by(ExternalShareOutboxRecord.updated_at, ExternalShareOutboxRecord.id)
                .limit(limit)
            ).all()
            return [
                {
                    "shareId": row.share_id,
                    "rosterWeekId": row.publication_id or row.roster_week_id,
                    "attempts": row.attempts,
                }
                for row in rows
            ]

    def _prepare_direct_external_share_revocation(self, share_id: str) -> bool:
        """Retain direct-revoke intent for retries without rewriting its create receipt."""
        if type(share_id) is not str or not _SHARE_ID.fullmatch(share_id):
            raise WorkflowError("The public share identifier is invalid.")
        with self._session() as session:
            self._begin_serialized_write(session)
            row = session.scalar(select(ExternalShareOutboxRecord).where(ExternalShareOutboxRecord.share_id == share_id))
            # The gateway may list a share absent from this local generation.
            if row is None:
                session.rollback()
                return False
            if row.status in {"revocation_pending", "revoked"}:
                session.rollback()
                return True
            if row.status not in {"pending", "delivering", "delivered"}:
                raise WorkflowConflictError("This public share has invalid delivery evidence.")
            row.status = "revocation_pending"
            row.error = None
            row.updated_at = self._now()
            self._audit(session, "external_share_revocation_requested", row.roster_week_id, {"shareIdSuffix": row.share_id[-8:]})
            session.commit()
            return True

    def complete_external_share_revocation(self, share_id: str) -> None:
        normalized = share_id.strip()
        if not normalized:
            raise WorkflowError("The public share identifier is invalid.")
        with self._session() as session:
            self._begin_serialized_write(session)
            row = session.scalar(
                select(ExternalShareOutboxRecord).where(
                    ExternalShareOutboxRecord.share_id == normalized
                )
            )
            if row is None:
                raise WorkflowError("The public-share outbox receipt was not found.")
            if row.status == "revoked":
                session.rollback()
                return
            if row.status != "revocation_pending":
                raise WorkflowConflictError("This public share is not awaiting revocation.")
            row.status = "revoked"
            row.error = None
            row.updated_at = self._now()
            self._audit(
                session,
                "external_share_revoked",
                row.roster_week_id,
                {"shareIdSuffix": row.share_id[-8:]},
            )
            session.commit()

    def fail_external_share_revocation(self, share_id: str, *, error_code: str) -> None:
        normalized = share_id.strip()
        if not normalized:
            raise WorkflowError("The public share identifier is invalid.")
        safe_error = (error_code or "revocation_failed").strip()[:160]
        with self._session() as session:
            self._begin_serialized_write(session)
            row = session.scalar(
                select(ExternalShareOutboxRecord).where(
                    ExternalShareOutboxRecord.share_id == normalized
                )
            )
            if row is None:
                raise WorkflowError("The public-share outbox receipt was not found.")
            if row.status != "revocation_pending":
                session.rollback()
                return
            row.attempts += 1
            row.error = safe_error
            row.updated_at = self._now()
            session.commit()

    @staticmethod
    def _decode_share_command(raw: str) -> dict[str, object]:
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as error:
            raise WorkflowError("The saved public-share command is invalid.") from error
        if not isinstance(value, dict):
            raise WorkflowError("The saved public-share command is invalid.")
        return value
