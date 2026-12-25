"""Text-only support and own receipts for a currently verified account.

This service owns no roster write capability, attachment access or global inbox
query. Account binding is resolved from the principal at every operation.
"""
from hashlib import sha256
import os
import re
from typing import Mapping

from nicegui_app.application_mode import current_application_mode
from nicegui_app.config import POLICY_VERSION
from nicegui_app.release_evidence import release_source_fingerprint
from nicegui_app.services.member_authorization import resolve_actor
from nicegui_app.services.public_support import _bounded_text
from nicegui_app.services.support_incidents import (
    ALLOWED_ROUTE_CATEGORIES, IncidentReportInput, IncidentValidationError, SupportInbox,
)


def report_from_member_payload(payload):
    if not isinstance(payload, Mapping) or set(payload) != {
            "route_category", "expected_behavior", "actual_behavior", "reproduction_steps", "impact"}:
        raise IncidentValidationError("member support payload shape is invalid")
    route = payload["route_category"]
    if not isinstance(route, str) or route not in ALLOWED_ROUTE_CATEGORIES:
        raise IncidentValidationError("member support category is invalid")
    steps = _bounded_text(payload["reproduction_steps"], maximum=1600, required=True)
    return IncidentReportInput(source="member_ui", actor_mode="member", route_category=route,
        workflow_action="page_view",
        expected_behavior=_bounded_text(payload["expected_behavior"], maximum=1200, required=True),
        actual_behavior=_bounded_text(payload["actual_behavior"], maximum=1200, required=True),
        reproduction_steps=tuple(line.strip() for line in steps.splitlines() if line.strip()),
        impact=_bounded_text(payload["impact"], maximum=800))


def _receipt(summary):
    # No source paths, actor digest, attachment names, narrative or other INCs.
    return {"incidentId": summary.incident_id, "status": summary.lifecycle_status,
        "createdAt": summary.created_at_utc, "routeCategory": summary.route_category,
        "submissionId": summary.submission_id, "storedLocally": True, "sentExternally": False}


class MemberSupport:
    def __init__(self, portal, *, inbox=None):
        self.portal = portal
        self.inbox = inbox or SupportInbox()

    def _owner(self):
        principal = self.portal._guard()
        workflow = self.portal._workflow
        with workflow._session() as session:
            workflow._begin_consistent_read(session)
            actor = resolve_actor(session, principal, require_team=False, allow_reader=True)
            return sha256(("support-owner/2\0" + actor.account.id).encode("utf8")).hexdigest()

    def submit(self, payload, *, submission_id):
        self.portal._guard()
        report = report_from_member_payload(payload)
        fingerprint, _ = release_source_fingerprint()
        # Fingerprinting can take time; resolve current account/binding only
        # after preparation, immediately before the support-store operation.
        owner = self._owner()
        summary = self.inbox.create_incident(report,
            application_version=os.getenv("SING_YIN_RELEASE_VERSION", POLICY_VERSION),
            source_fingerprint=fingerprint, application_mode=current_application_mode().mode,
            environment={"submission_channel": "authenticated_account"},
            health_summary={"capture": "ok"}, attachments=(),
            owner_account_digest=owner, submission_id=submission_id)
        if self._owner() != owner:
            raise PermissionError("Support receipt account binding changed.")
        return _receipt(summary)

    def receipts(self, *, original_submission=None):
        """Return recent receipts and, when requested, an older owned submission."""
        if original_submission is not None and (type(original_submission) is not str
                or re.fullmatch(r"[a-f0-9]{32}", original_submission) is None):
            raise ValueError("Select an original support submission.")
        owner = self._owner()
        owned = self.inbox.member_receipts(owner)
        rows = owned[:20]
        if original_submission is not None:
            original = next((row for row in owned[20:] if row.submission_id == original_submission), None)
            if original is not None:
                rows += (original,)
        if self._owner() != owner:
            raise PermissionError("Support receipt account binding changed.")
        return tuple(_receipt(row) for row in rows)

    def receipt(self, incident_id):
        owner = self._owner()
        result = _receipt(self.inbox.member_receipt(incident_id, owner))
        if self._owner() != owner:
            raise PermissionError("Support receipt account binding changed.")
        return result
