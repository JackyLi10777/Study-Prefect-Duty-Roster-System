"""RosterWorkflow-compatible adapter for an isolated guest workspace.

The adapter reuses the real roster policy and generator while keeping every
mutable fact inside :class:`GuestWorkspaceRegistry`.  It must never acquire a
database session, read or write a file, call a network service, invoke AI, or
schedule work.
"""

from __future__ import annotations

from roster_core.schedule_draft import draft_kind
from roster_core.command_identity import operation_fingerprint

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import secrets
from typing import Any

from nicegui_app.access_context import AccessMode, Capability, PageContext
from nicegui_app.roster_export_profile import (
    BUILT_INS, ExportProfileCatalogSnapshot, builtin_export_profile, profile_number,
)
from nicegui_app.services.guest_workspace import (
    DEMO_FIXTURE_VERSION,
    GuestCommandConflict,
    GuestRevisionConflict,
    GuestWorkspaceRegistry,
    GuestWorkspaceView,
    demo_fixture,
)
from nicegui_app.services.workflow_types import (
    FairnessDiscrepancy,
    FairnessReconciliationReport,
    HandoverBackupPackage,
    LEGACY_FIXED_WEEKDAY,
    LeaveAdjustmentResult,
    PolicyCommandResult,
    PrefectInput,
    PrefectPatch,
    WorkflowConflictError,
    WorkflowError,
    prefect_input_from_patch,
)
from roster_core.generator import validate_assignments
from roster_core.models import Assignment, Prefect
from roster_core.policy_settings import PolicyRevision, PolicySettings, ResetPreview
from roster_policy.configurable import WeeklyPolicy
from nicegui_app.services.guest_policy import (
    GuestPolicyRepository, guest_policy_command_id, policy_reference_revision,
)
from nicegui_app.services.guest_policy_calendars import GuestPolicyCalendarMixin
from nicegui_app.services.guest_dated_drafts import GuestDatedDraftMixin
from nicegui_app.services.guest_publication import GuestPublicationMixin
from nicegui_app.services.publication_types import rows_with_publication_fairness
from roster_policy import (
    DutyPost,
    PrefectRole,
    RosterPolicyError,
    SchoolDay,
    can_assign_role,
    is_chinese_display_name,
    is_room_open,
    required_posts_for_day,
)


DEMO_POLICY_VERSION = f"guest-demo-{DEMO_FIXTURE_VERSION}"
_DEMO_BACKUP_NAME = "DEMO_MEMORY_SNAPSHOT"


def _parse_cell_key(cell_key: str) -> tuple[SchoolDay, DutyPost, int]:
    parts = str(cell_key).strip().upper().split(":")
    if len(parts) != 3:
        raise WorkflowError("Draft cell key must be DAY:POST:SLOT.")
    try:
        day = SchoolDay[parts[0]]
        post = DutyPost[parts[1]]
        slot_index = int(parts[2])
    except (KeyError, ValueError) as error:
        raise WorkflowError("Draft cell key contains an invalid stable code.") from error
    if slot_index < 1 or slot_index > required_posts_for_day(day).count(post):
        raise WorkflowError("Draft cell key does not identify a required roster slot.")
    return day, post, slot_index


class _DemoMaintenanceStatus:
    active = False
    recovery_required = False
    reason = ""


class _DemoPath(str):
    """Path-shaped UI value which cannot perform filesystem operations."""

    @property
    def name(self) -> str:
        return str(self).rsplit("/", 1)[-1].rsplit("\\", 1)[-1]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _datetime_text(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


def _parse_datetime(value: object) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError as error:
        raise WorkflowError("Guest demo state contains an invalid timestamp.") from error




class GuestWorkspaceAdapter(GuestPolicyCalendarMixin, GuestPublicationMixin, GuestDatedDraftMixin):
    """A bounded guest implementation of the page-facing workspace port."""

    def __init__(
        self,
        context: PageContext,
        registry: GuestWorkspaceRegistry,
        *,
        workspace_id: str | None,
        tab_id: str | None,
        initial_view: GuestWorkspaceView | None = None,
        snapshot_publisher: Callable[[GuestWorkspaceView], None] | None = None,
    ) -> None:
        if context.principal.mode is not AccessMode.GUEST:
            raise ValueError("GuestWorkspaceAdapter requires a verified guest principal.")
        context.require(Capability.DEMO_DATA_READ)
        session_id = context.principal.session_id
        if not session_id:
            raise ValueError("GuestWorkspaceAdapter requires a guest session ID.")
        self._context = context
        self._registry = registry
        self._session_id = session_id
        self._workspace_id = workspace_id or f"pending-{secrets.token_urlsafe(12)}"
        self._tab_id = tab_id or self._workspace_id
        self._initial_view = initial_view or GuestWorkspaceView(
            session_id=session_id,
            workspace_id=self._workspace_id,
            tab_id=self._tab_id,
            revision=0,
            expires_at=int(datetime.now(timezone.utc).timestamp()) + 30 * 60,
            state=demo_fixture(),
        )
        self._bound = bool(workspace_id and tab_id)
        self._snapshot_publisher = snapshot_publisher
        if self._bound:
            self._initial_view = self._registry.create_workspace(
                session_id=session_id,
                tab_id=self._tab_id,
                workspace_id=self._workspace_id,
            )

    @property
    def is_bound(self) -> bool:
        return self._bound

    def bind_workspace(self, *, workspace_id: str, tab_id: str) -> GuestWorkspaceView:
        """Attach a rendered page to NiceGUI's stable browser-tab identity.

        Initial page composition happens before the websocket handshake, so
        NiceGUI has not exposed its sessionStorage-backed ``tab_id`` yet.
        Event callbacks cannot run before the handshake; binding here therefore
        prevents provisional page clients from consuming the four-tab guest
        capacity while keeping all later mutations on the stable tab workspace.
        """

        self._context.require(Capability.DEMO_DATA_READ)
        view = self._registry.create_workspace(
            session_id=self._session_id,
            tab_id=tab_id,
            workspace_id=workspace_id,
        )
        self._workspace_id = workspace_id
        self._tab_id = tab_id
        self._initial_view = view
        self._bound = True
        return view

    @property
    def access_mode(self) -> AccessMode:
        """Make deny-by-default service boundaries explicit."""

        return AccessMode.GUEST

    @property
    def workspace_id(self) -> str:
        self._require_read()
        return self._workspace_id

    def maintenance_status(self) -> _DemoMaintenanceStatus:
        self._require_read()
        return _DemoMaintenanceStatus()

    def pending_backup_obligation_count(self) -> int:
        """Guest data is ephemeral and never owes an official disk snapshot."""
        self._require_read()
        return 0

    def export_profiles(self):
        self._require_read()
        return ExportProfileCatalogSnapshot(tuple(builtin_export_profile(identity) for identity in BUILT_INS),
                                            BUILT_INS[0], 0)

    def export_profile(self, profile_id=None, *, version=None):
        self._require_read()
        identity = BUILT_INS[0] if profile_id is None else profile_id
        if identity not in BUILT_INS or (version is not None and profile_number(version) != 1):
            raise WorkflowError("Choose one of the demonstration export profiles.")
        return builtin_export_profile(identity)

    def _policy_settings(self) -> PolicySettings:
        self._require_read()
        return PolicySettings(GuestPolicyRepository(self._registry, self._view(), self._commit))

    def policy_current(self, year_start: int) -> PolicyRevision:
        return self._policy_settings().current(year_start)

    def policy_impact_preview(self, year_start, policy, from_date):
        from roster_core.policy_impact import preview_policy_impact
        from nicegui_app.services.guest_dated_drafts import validate_draft_state, draft_reference_snapshot
        self._require_read()
        state = self._state()
        drafts = tuple(draft_reference_snapshot(state, (identity,len(documents)))
                       for identity,documents in validate_draft_state(state).items())
        return preview_policy_impact(year_start,policy,from_date,drafts,self._guest_current_publications(state))

    def policy_revision(self, year_start: int, revision: int) -> PolicyRevision:
        return self._policy_settings().revision(year_start, revision)

    def policy_reset_preview(self, year_start: int) -> ResetPreview:
        return self._policy_settings().preview_reset(year_start)

    def _policy_write(
        self, action: Callable[[PolicySettings, str], PolicyRevision], *, command_id: str,
    ) -> PolicyCommandResult:
        self._require_modify()
        command_id = guest_policy_command_id(command_id)
        if not self._bound:
            raise WorkflowError("The demo workspace is still connecting. Try the action again.")
        repository = GuestPolicyRepository(self._registry, self._view(), self._commit)
        revision = action(PolicySettings(repository), command_id)
        return PolicyCommandResult(command_id, revision, "not_applicable", replayed=repository.replayed)

    def initialize_policy(self, year_start: int, *, command_id: str) -> PolicyCommandResult:
        return self._policy_write(
            lambda settings, command: settings.initialize(year_start, command_id=command), command_id=command_id,
        )

    def save_policy(
        self, year_start: int, policy: WeeklyPolicy, *, expected_revision: int, command_id: str,
    ) -> PolicyCommandResult:
        return self._policy_write(lambda settings, command: settings.save(
            year_start, policy, expected_revision=expected_revision, command_id=command,
        ), command_id=command_id)

    def policy_copy_preview(self, source_year, target_year, sections):
        from roster_core.policy_settings import copy_policy_sections
        return copy_policy_sections(self.policy_current(source_year), target_year, sections)

    def initialize_configured_policy(self, year_start, policy, *, command_id):
        return self._policy_write(lambda settings, command: settings.initialize_configured(
            year_start, policy, command_id=command), command_id=command_id)

    def reset_policy(self, preview: ResetPreview, *, command_id: str) -> PolicyCommandResult:
        return self._policy_write(
            lambda settings, command: settings.reset(preview, command_id=command), command_id=command_id,
        )

    def policy_command_result(self, *, command_id: str) -> PolicyCommandResult | None:
        self._require_read()
        command_id = guest_policy_command_id(command_id)
        if not self._bound:
            raise WorkflowError("The demo workspace is still connecting. Try the action again.")
        receipt = self._registry.command_result(
            session_id=self._session_id, workspace_id=self._workspace_id,
            tab_id=self._tab_id, command_id=command_id,
        )
        if receipt is None or receipt.policy_result_reference is None:
            return None
        stored = policy_reference_revision(receipt.state, receipt.policy_result_reference)
        settings = PolicySettings(GuestPolicyRepository(self._registry, receipt, self._commit))
        return PolicyCommandResult(
            command_id, settings.revision(stored.year_start, stored.revision), "not_applicable", replayed=True,
        )

    def prefect_loads(self) -> dict[str, float]:
        self._require_read()
        return {str(row["id"]): float(row["historyWeight"]) for row in self.prefects()}

    def prefects(self) -> list[dict[str, object]]:
        self._require_read()
        state = self._state()
        rows = [self._prefect_output(row) for row in state.get("prefects", []) if row.get("active", True)]
        return sorted(rows, key=lambda row: str(row["nameZh"]))

    def prefect(self, prefect_id: str) -> dict[str, object]:
        self._require_read()
        state = self._state()
        return self._prefect_output(self._prefect_record(state, prefect_id))

    def create_prefect(
        self,
        prefect_input: PrefectInput,
        *,
        command_id: str | None = None,
    ) -> dict[str, object]:
        self._require_modify()
        self._validate_prefect_input(prefect_input)
        view = self._view()
        state = view.state
        self._assert_assist_fixed_day_available(state, prefect_input)
        record = {
            "id": f"demo-prefect-{secrets.token_hex(6)}",
            "nameZh": prefect_input.name_zh.strip(),
            "nameEn": prefect_input.name_en.strip() if prefect_input.name_en else None,
            "form": prefect_input.form,
            "className": prefect_input.class_name.strip(),
            "roleCode": prefect_input.role_code,
            "availableDays": self._sorted_days(prefect_input.available_days),
            "historyWeight": float(prefect_input.history_weight),
            "historyDuties": int(prefect_input.history_duties),
            "historyWeightAnchor": float(prefect_input.history_weight),
            "historyDutiesAnchor": int(prefect_input.history_duties),
            "needsMentoring": bool(prefect_input.needs_mentoring),
            "fixedGeneralDuty": prefect_input.fixed_general_duty,
            "remarks": prefect_input.remarks.strip(),
            "version": 1,
            "active": True,
            "fictional": True,
            "createdAt": _datetime_text(_now()),
            "updatedAt": _datetime_text(_now()),
        }
        state.setdefault("prefects", []).append(record)
        self._commit(view, state, "prefect-create", command_id=command_id)
        return self._prefect_output(record)

    def update_prefect(
        self,
        prefect_id: str,
        prefect_input: PrefectInput,
        *,
        expected_version: int | None = None,
        command_id: str | None = None,
    ) -> dict[str, object]:
        self._require_modify()
        self._validate_prefect_input(prefect_input)
        view = self._view()
        state = view.state
        record = self._prefect_record(state, prefect_id)
        if not record.get("active", True):
            raise WorkflowConflictError("This demo prefect was archived in another tab.")
        current_version = int(record.get("version", 1))
        reviewed_version = current_version if expected_version is None else expected_version
        if current_version != reviewed_version:
            raise WorkflowConflictError("This demo prefect changed in another tab.")
        self._assert_assist_fixed_day_available(
            state,
            prefect_input,
            exclude_prefect_id=prefect_id,
        )
        record.update(
            {
                "nameZh": prefect_input.name_zh.strip(),
                "nameEn": prefect_input.name_en.strip() if prefect_input.name_en else None,
                "form": prefect_input.form,
                "className": prefect_input.class_name.strip(),
                "roleCode": prefect_input.role_code,
                "availableDays": self._sorted_days(prefect_input.available_days),
                "needsMentoring": bool(prefect_input.needs_mentoring),
                "fixedGeneralDuty": prefect_input.fixed_general_duty,
                "remarks": prefect_input.remarks.strip(),
                "version": current_version + 1,
                "fictional": True,
                "updatedAt": _datetime_text(_now()),
            }
        )
        self._commit(view, state, "prefect-update", command_id=command_id)
        return self._prefect_output(record)

    def patch_prefect(
        self,
        prefect_id: str,
        changes: dict[str, object],
        *,
        expected_version: int,
        command_id: str | None = None,
    ) -> dict[str, object]:
        prefect_input = self.validate_prefect_patch(
            prefect_id,
            changes,
            expected_version=expected_version,
        )
        return self.update_prefect(
            prefect_id,
            prefect_input,
            expected_version=expected_version,
            command_id=command_id,
        )

    def patch_prefects_batch(
        self,
        patches: Iterable[PrefectPatch],
        *,
        command_id: str | None = None,
    ) -> dict[str, object]:
        """Apply the same all-or-none inline contract to one demo workspace."""

        self._require_modify()
        normalized = tuple(sorted(tuple(patches), key=lambda item: item.prefect_id))
        if not normalized:
            raise WorkflowError("No prefect changes were provided.")
        prefect_ids = [patch.prefect_id.strip() for patch in normalized]
        if any(not prefect_id for prefect_id in prefect_ids):
            raise WorkflowError("Prefect ID is required.")
        if len(prefect_ids) != len(set(prefect_ids)):
            raise WorkflowError("A prefect may appear only once in a batch patch.")
        stable_command_id = (command_id or "").strip()
        if not stable_command_id:
            raise WorkflowError("A stable command ID is required for a batch patch.")
        request_payload = {
            "patches": [
                {
                    "prefectId": patch.prefect_id,
                    "expectedVersion": patch.expected_version,
                    "changes": {
                        key: patch.changes[key]
                        for key in sorted(patch.changes)
                    },
                }
                for patch in normalized
            ]
        }
        request_digest = hashlib.sha256(
            json.dumps(
                request_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        if self._bound:
            replay = self._registry.replay_command(
                session_id=self._session_id,
                workspace_id=self._workspace_id,
                tab_id=self._tab_id,
                command_id=stable_command_id,
                request_digest=request_digest,
            )
            if replay is not None:
                self._initial_view = replay
                replayed_rows = [
                    self._prefect_output(self._prefect_record(replay.state, prefect_id))
                    for prefect_id in prefect_ids
                ]
                return {"updated": replayed_rows, "conflicts": [], "errors": []}

        view = self._view()
        state = view.state
        records: dict[str, dict[str, Any]] = {}
        inputs: dict[str, PrefectInput] = {}
        conflicts: list[dict[str, object]] = []
        errors: list[dict[str, object]] = []
        patch_by_id = {patch.prefect_id: patch for patch in normalized}
        for patch in normalized:
            try:
                record = self._prefect_record(state, patch.prefect_id)
            except WorkflowError as error:
                errors.append({"prefectId": patch.prefect_id, "message": str(error)})
                continue
            records[patch.prefect_id] = record
            current = self._prefect_output(record)
            if not record.get("active", True) or int(record.get("version", 1)) != patch.expected_version:
                conflicts.append(
                    {
                        "prefectId": patch.prefect_id,
                        "latest": current,
                        "changes": dict(patch.changes),
                    }
                )
                continue
            try:
                prefect_input = prefect_input_from_patch(current, patch)
                self._validate_prefect_input(prefect_input)
            except WorkflowError as error:
                errors.append({"prefectId": patch.prefect_id, "message": str(error)})
            else:
                inputs[patch.prefect_id] = prefect_input

        if not conflicts and not errors:
            fixed_day_owners: dict[str, list[str]] = {}
            for record in state.get("prefects", []):
                if not record.get("active", True) or record.get("roleCode") != "assistant_head":
                    continue
                final_input = inputs.get(str(record["id"]))
                day = final_input.fixed_general_duty if final_input is not None else str(record.get("fixedGeneralDuty", "NONE"))
                if day != "NONE":
                    fixed_day_owners.setdefault(day, []).append(str(record["id"]))
            duplicate_ids = {
                prefect_id
                for owners in fixed_day_owners.values()
                if len(owners) > 1
                for prefect_id in owners
                if prefect_id in patch_by_id
            }
            errors.extend(
                {
                    "prefectId": prefect_id,
                    "message": "Another active Assistant Head Study Prefect already owns this fixed weekday.",
                }
                for prefect_id in sorted(duplicate_ids)
            )

        if conflicts or errors:
            return {"updated": [], "conflicts": conflicts, "errors": errors}

        updated_at = _datetime_text(_now())
        for patch in normalized:
            record = records[patch.prefect_id]
            prefect_input = inputs[patch.prefect_id]
            record.update(
                {
                    "nameEn": prefect_input.name_en.strip() if prefect_input.name_en else None,
                    "form": prefect_input.form,
                    "className": prefect_input.class_name.strip(),
                    "availableDays": self._sorted_days(prefect_input.available_days),
                    "needsMentoring": bool(prefect_input.needs_mentoring),
                    "fixedGeneralDuty": prefect_input.fixed_general_duty,
                    "remarks": prefect_input.remarks.strip(),
                    "version": patch.expected_version + 1,
                    "fictional": True,
                    "updatedAt": updated_at,
                }
            )
        committed = self._commit(
            view,
            state,
            "prefect-batch-patch",
            command_id=stable_command_id,
            request_digest=request_digest,
        )
        committed_rows = [
            self._prefect_output(self._prefect_record(committed.state, prefect_id))
            for prefect_id in prefect_ids
        ]
        return {"updated": committed_rows, "conflicts": [], "errors": []}

    def validate_prefect_patch(
        self,
        prefect_id: str,
        changes: dict[str, object],
        *,
        expected_version: int,
    ) -> PrefectInput:
        """Validate one demo row without mutating the session workspace."""

        current = self.prefect(prefect_id)
        if int(current["version"]) != expected_version:
            raise WorkflowConflictError("This demo prefect changed in another tab.")
        prefect_input = prefect_input_from_patch(
            current,
            PrefectPatch(
                prefect_id=prefect_id,
                changes=changes,
                expected_version=expected_version,
            ),
        )
        self._validate_prefect_input(prefect_input)
        view = self._view()
        self._assert_assist_fixed_day_available(
            view.state,
            prefect_input,
            exclude_prefect_id=prefect_id,
        )
        return prefect_input

    def archive_prefect(
        self,
        prefect_id: str,
        *,
        expected_version: int | None = None,
        command_id: str | None = None,
    ) -> None:
        self._require_modify()
        view = self._view()
        state = view.state
        record = self._prefect_record(state, prefect_id)
        if not record.get("active", True):
            raise WorkflowError("Demo prefect is already archived.")
        current_version = int(record.get("version", 1))
        reviewed_version = current_version if expected_version is None else expected_version
        if current_version != reviewed_version:
            raise WorkflowConflictError("This demo prefect changed in another tab.")
        record["active"] = False
        record["version"] = current_version + 1
        self._commit(view, state, "prefect-archive", command_id=command_id)

    def import_prefects(
        self,
        prefect_inputs: Iterable[PrefectInput],
        *,
        command_id: str | None = None,
    ) -> list[dict[str, object]]:
        """Retain UI shape while denying every guest import at the service edge."""

        del prefect_inputs, command_id
        self._context.require(Capability.DATA_IMPORT)
        raise WorkflowError("Guest data import remains disabled in the browser-only workspace.")

    def declare_leave(
        self,
        *,
        week_start: date,
        prefect_id: str,
        day: str,
        reason: str | None = None,
        expected_version: int | None = None,
        command_id: str | None = None,
    ) -> dict[str, object]:
        self._require_modify()
        self._require_monday(week_start)
        if day not in SchoolDay.__members__:
            raise WorkflowError("Leave declaration contains an invalid weekday.")
        view = self._view()
        digest = operation_fingerprint("leave-declare", {"week": week_start.isoformat(), "person": prefect_id,
            "day": day, "reason": reason.strip() if reason else None, "version": expected_version})
        replay = self._replay_guest_publication_command(view, command_id, digest) if command_id else None
        if replay is not None:
            declaration = next((row for row in replay.state.get("preGenerationLeave", [])
                if row["weekStart"] == week_start.isoformat() and row["prefectId"] == prefect_id and row["day"] == day), None)
            if (declaration is None or not declaration.get("active", True)
                    or expected_version is None or declaration["version"] != expected_version + 1):
                raise WorkflowConflictError("The saved demo leave has changed since this command. Refresh its current state.")
            return self._leave_output(declaration, self._prefect_record(replay.state, prefect_id))
        state = view.state
        prefect = self._prefect_record(state, prefect_id)
        if not prefect.get("active", True):
            raise WorkflowError("The selected demo prefect is not active.")
        if any(value.status == "published" and draft_kind(value.plan) == "weekly"
               and value.plan.schedule.dates[0] == week_start
               for value in self._guest_current_publications(state)):
            raise WorkflowError("A published demo roster must use a post-publication leave adjustment.")
        now = _now()
        leaves = state.setdefault("preGenerationLeave", [])
        declaration = next(
            (
                row
                for row in leaves
                if row["weekStart"] == week_start.isoformat()
                and row["prefectId"] == prefect_id
                and row["day"] == day
            ),
            None,
        )
        if declaration is None:
            if expected_version not in {None, 0}:
                raise WorkflowConflictError("This demo leave declaration changed in another tab.")
            declaration = {
                "id": self._next_integer_id(leaves),
                "weekStart": week_start.isoformat(),
                "prefectId": prefect_id,
                "day": day,
                "reason": reason.strip() if reason else None,
                "active": True,
                "version": 1,
                "createdAt": _datetime_text(now),
                "updatedAt": _datetime_text(now),
            }
            leaves.append(declaration)
        else:
            current_version = int(declaration.get("version", 1))
            if expected_version is not None and current_version != expected_version:
                raise WorkflowConflictError("This demo leave declaration changed in another tab.")
            declaration["reason"] = reason.strip() if reason else None
            declaration["active"] = True
            declaration["version"] = current_version + 1
            declaration["updatedAt"] = _datetime_text(now)
        self._commit(view, state, "leave-declare", command_id=command_id, request_digest=digest)
        return self._leave_output(declaration, prefect)

    def cancel_pre_generation_leave(
        self,
        leave_declaration_id: int,
        *,
        expected_version: int | None = None,
        command_id: str | None = None,
    ) -> None:
        self._require_modify()
        view = self._view()
        digest = operation_fingerprint("leave-cancel", {"id": leave_declaration_id, "version": expected_version})
        if command_id and self._replay_guest_publication_command(view, command_id, digest) is not None:
            return
        state = view.state
        declaration = next(
            (
                row
                for row in state.get("preGenerationLeave", [])
                if int(row["id"]) == leave_declaration_id and row.get("active", True)
            ),
            None,
        )
        if declaration is None:
            raise WorkflowError("The demo leave declaration was not found.")
        current_version = int(declaration.get("version", 1))
        if expected_version is not None and current_version != expected_version:
            raise WorkflowConflictError("This demo leave declaration changed in another tab.")
        if any(value.status == "published" and draft_kind(value.plan) == "weekly"
               and value.plan.schedule.dates[0].isoformat() == declaration["weekStart"]
               for value in self._guest_current_publications(state)):
            raise WorkflowError("A published demo roster must use a post-publication leave adjustment.")
        declaration["active"] = False
        declaration["version"] = current_version + 1
        declaration["updatedAt"] = _datetime_text(_now())
        self._commit(view, state, "leave-cancel", command_id=command_id, request_digest=digest)

    def pre_generation_leaves(self, week_start: date, *, include_inactive: bool = False) -> list[dict[str, object]]:
        self._require_read()
        self._require_monday(week_start)
        state = self._state()
        prefects = {str(row["id"]): row for row in state.get("prefects", [])}
        rows = [
            {**self._leave_output(row, prefects[str(row["prefectId"])]),
             **({"active": bool(row.get("active", True))} if include_inactive else {})}
            for row in state.get("preGenerationLeave", [])
            if (include_inactive or row.get("active", True)) and row["weekStart"] == week_start.isoformat()
        ]
        return sorted(rows, key=lambda row: (str(row["day"]), str(row["prefectName"])))

    def dashboard_summary(self, week_start: date) -> dict[str, object]:
        """Project the dashboard from one isolated workspace read."""
        self._require_read()
        state = self._state()
        selected = self._guest_dated_summaries(state, week_start=week_start)
        latest = self._guest_dated_summaries(state)[:1]
        return {
            "hasPrefects": any(row.get("active", True) for row in state.get("prefects", [])),
            "selectedWeek": selected[0].dashboard_week() if selected else None,
            "recentWeeks": [item.dashboard_week() for item in latest],
        }

    def fairness_rows(self) -> list[dict[str, object]]:
        self._require_read()
        return self._fairness_rows_from_state(self._state())


    def _fairness_rows_from_state(self, state: Mapping[str, Any]) -> list[dict[str, object]]:
        rows = [
            {
                "id": row["id"],
                "nameZh": row["nameZh"],
                "form": row["form"],
                "className": row["className"],
                "historyWeight": float(row.get("historyWeight", 0.0)),
                "historyDuties": int(row.get("historyDuties", 0)),
            }
            for row in state.get("prefects", [])
            if row.get("active", True)
        ]
        return rows_with_publication_fairness(rows, self._guest_current_publications(state))

    def reconcile_fairness(self) -> FairnessReconciliationReport:
        self._require_read()
        state = self._state()
        event_totals: dict[str, list[float | int]] = defaultdict(lambda: [0.0, 0])
        for event in state.get("fairnessEvents", []):
            totals = event_totals[str(event["prefectId"])]
            totals[0] = float(totals[0]) + float(event["delta"])
            totals[1] = int(totals[1]) + int(event["dutyDelta"])
        discrepancies: list[FairnessDiscrepancy] = []
        for row in state.get("prefects", []):
            totals = event_totals[str(row["id"])]
            anchor_weight = float(
                row.get("historyWeightAnchor", float(row.get("historyWeight", 0.0)) - float(totals[0]))
            )
            anchor_duties = int(
                row.get("historyDutiesAnchor", int(row.get("historyDuties", 0)) - int(totals[1]))
            )
            expected_weight = round(anchor_weight + float(totals[0]), 4)
            expected_duties = anchor_duties + int(totals[1])
            actual_weight = float(row.get("historyWeight", 0.0))
            actual_duties = int(row.get("historyDuties", 0))
            if abs(expected_weight - actual_weight) > 0.0001 or expected_duties != actual_duties:
                discrepancies.append(
                    FairnessDiscrepancy(
                        prefect_id=str(row["id"]),
                        expected_weight=expected_weight,
                        actual_weight=actual_weight,
                        expected_duties=expected_duties,
                        actual_duties=actual_duties,
                    )
                )
        return FairnessReconciliationReport(len(state.get("prefects", [])), tuple(discrepancies))


    def backup_status(self) -> dict[str, object]:
        self._require_read()
        state = self._state()
        created_at = _parse_datetime(state.get("demoBackupAt"))
        path = _DemoPath(_DEMO_BACKUP_NAME) if created_at else None
        return {
            "databasePath": "DEMO · memory only",
            "backupDirectory": "DEMO · no durable storage",
            "latestSuccess": True if created_at else None,
            "latestPath": path,
            "latestCreatedAt": created_at,
            "latestVerification": (
                {
                    "valid": True,
                    "reasonCode": "demo_memory_only",
                    "integrity": "simulated",
                    "sha256": hashlib.sha256(self._workspace_id.encode("utf-8")).hexdigest(),
                }
                if created_at
                else None
            ),
        }

    def backup_inventory(self, limit: int = 12) -> dict[str, object]:
        self._require_read()
        del limit
        status = self.backup_status()
        items = []
        if status["latestPath"]:
            items.append(
                {
                    "path": status["latestPath"],
                    "createdAt": status["latestCreatedAt"],
                    "sizeBytes": 0,
                    "verification": status["latestVerification"],
                }
            )
        return {
            "items": items,
            "checkedCount": len(items),
            "verifiedCount": len(items),
            "invalidCount": 0,
            "invalidReasonCounts": {},
        }

    def backup_overview(self, limit: int = 12, *, refresh: bool = False) -> dict[str, object]:
        """Return the same bounded evidence shape as the durable workspace."""
        self._require_read()
        status = self.backup_status()
        # This adapter creates a reversible memory checkpoint, never a disk
        # recovery snapshot. The mutation still requires its existing grant.
        status["manualSnapshotSupported"] = True
        inventory = self.backup_inventory(limit=limit)
        readiness = self.handover_readiness()
        return {
            "status": status,
            "inventory": inventory,
            "readiness": readiness,
            "evidenceGeneratedAt": _now(),
        }

    def create_verified_backup(self) -> _DemoPath:
        """Create only a reversible in-memory checkpoint marker."""

        self._require_modify()
        view = self._view()
        state = view.state
        state["demoBackupAt"] = _datetime_text(_now())
        state["demoBackupState"] = self._registry.encode_memory_checkpoint(state)
        self._commit(view, state, "demo-backup")
        return _DemoPath(_DEMO_BACKUP_NAME)

    def review_demo_backup(self, backup_path: object) -> dict[str, object]:
        """Review one memory checkpoint and its CAS revision; not a file digest."""
        self._require_read()
        if str(backup_path) != _DEMO_BACKUP_NAME:
            raise WorkflowError("Only the in-memory demo checkpoint can be reviewed.")
        view = self._view()
        if not isinstance(view.state.get("demoBackupState"), dict):
            raise WorkflowError("The demo checkpoint is missing. Create a new checkpoint first.")
        self._registry.decode_memory_checkpoint(view.state["demoBackupState"])
        return {"demo": True, "workspaceRevision": view.revision,
                "createdAt": _parse_datetime(view.state.get("demoBackupAt"))}

    def restore_backup(
        self, backup_path: object, *, expected_sha256: str | None = None,
        expected_workspace_revision: int | None = None,
    ) -> dict[str, object]:
        """Restore only an in-memory demo checkpoint; never inspect a path."""

        self._require_modify()
        if expected_sha256 is not None:
            raise WorkflowError("File checksum verification is not supported for a memory-only demo checkpoint.")
        if expected_workspace_revision is not None and (
            type(expected_workspace_revision) is not int or expected_workspace_revision < 0
        ):
            raise WorkflowError("The reviewed demo workspace revision is invalid.")
        if str(backup_path) != _DEMO_BACKUP_NAME:
            raise WorkflowError("Only the in-memory demo checkpoint can be restored.")
        view = self._view()
        if expected_workspace_revision is not None and view.revision != expected_workspace_revision:
            raise WorkflowConflictError("This demo workspace changed after review. Review and confirm it again.")
        checkpoint = view.state.get("demoBackupState")
        if expected_workspace_revision is not None and not isinstance(checkpoint, dict):
            raise WorkflowError("The reviewed demo checkpoint is missing. Create a new checkpoint first.")
        restored = self._registry.decode_memory_checkpoint(checkpoint) if isinstance(checkpoint, dict) else demo_fixture()
        restored["demoBackupAt"] = _datetime_text(_now())
        restored["demoBackupState"] = deepcopy(checkpoint) if isinstance(checkpoint, dict) else demo_fixture()
        self._commit(view, restored, "demo-restore", reset_policy_history=True)
        path = _DemoPath(_DEMO_BACKUP_NAME)
        return {
            "restoredFrom": path,
            "preRestoreBackup": path,
            "restoredBackup": path,
            "demo": True,
        }

    def build_verified_handover_package(self) -> HandoverBackupPackage:
        self._context.require(Capability.DEMO_RESULT_DOWNLOAD)
        status = self.backup_status()
        if not status["latestPath"]:
            raise WorkflowError("Create an in-memory demo checkpoint first.")
        content = json.dumps(
            {
                "demo": True,
                "fictional": True,
                "message": "No official or durable data is contained in this demonstration.",
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
        return HandoverBackupPackage(
            filename="SYSS_DEMO_Handover.json",
            content=content,
            source_backup_path=status["latestPath"],  # type: ignore[arg-type]
        )

    def handover_readiness(self) -> dict[str, object]:
        self._require_read()
        state = self._state()
        status = self.backup_status()
        return {
            "activePrefectCount": sum(bool(row.get("active", True)) for row in state.get("prefects", [])),
            "rosterCount": len(state.get("datedDrafts", {})),
            "verifiedBackup": bool(status["latestVerification"]),
            "backupPath": status["latestPath"],
            "demo": True,
        }

    def prepare_new_school_year(self) -> dict[str, object]:
        self._require_modify()
        view = self._view()
        state = view.state
        active = [row for row in state.get("prefects", []) if row.get("active", True)]
        if not active:
            raise WorkflowError("The demo prefect directory is already empty.")
        active_ids = {str(row["id"]) for row in active}
        for row in active:
            row["active"] = False
            row["version"] = int(row.get("version", 1)) + 1
        cancelled = 0
        for leave in state.get("preGenerationLeave", []):
            if leave.get("active", True) and str(leave["prefectId"]) in active_ids:
                leave["active"] = False
                cancelled += 1
        self._commit(view, state, "demo-school-year-rollover")
        path = _DemoPath(_DEMO_BACKUP_NAME)
        return {
            "archivedPrefectCount": len(active),
            "cancelledLeaveCount": cancelled,
            "beforeBackup": path,
            "afterBackup": path,
            "demo": True,
        }

    def reset_demo_fixture(self) -> dict[str, object]:
        self._require_modify()
        view = self._view()
        self._commit(view, demo_fixture(), "demo-fixture-reset", reset_policy_history=True)
        return {"reset": True, "fixtureVersion": DEMO_FIXTURE_VERSION}

    def _require_read(self) -> None:
        self._context.require(Capability.DEMO_DATA_READ)

    def _require_modify(self) -> None:
        self._context.require(Capability.DEMO_STATE_MODIFY)

    def _view(self) -> GuestWorkspaceView:
        if not self._bound:
            return GuestWorkspaceView(
                session_id=self._initial_view.session_id,
                workspace_id=self._initial_view.workspace_id,
                tab_id=self._initial_view.tab_id,
                revision=self._initial_view.revision,
                expires_at=self._initial_view.expires_at,
                state=deepcopy(self._initial_view.state),
            )
        return self._registry.get_workspace(
            session_id=self._session_id,
            workspace_id=self._workspace_id,
            tab_id=self._tab_id,
        )

    def _state(self) -> dict[str, Any]:
        return self._view().state

    def _commit(
        self,
        view: GuestWorkspaceView,
        state: Mapping[str, Any],
        operation: str,
        *,
        command_id: str | None = None,
        request_digest: str | None = None,
        policy_result_reference: tuple[int, int] | None = None,
        calendar_result_reference: tuple[int, int] | None = None,
        draft_result_reference: tuple[str, int] | None = None,
        publication_result_reference: tuple[str, int] | None = None,
        reset_policy_history: bool = False,
    ) -> GuestWorkspaceView:
        if not self._bound:
            raise WorkflowError("The demo workspace is still connecting. Try the action again.")
        try:
            stable_command_id = (command_id or "").strip()
            receipt_id = stable_command_id or f"{operation}:{secrets.token_hex(12)}"
            updated = self._registry.replace_state(
                session_id=self._session_id,
                workspace_id=self._workspace_id,
                tab_id=self._tab_id,
                expected_revision=view.revision,
                command_id=receipt_id,
                state=state,
                request_digest=request_digest,
                policy_result_reference=policy_result_reference,
                calendar_result_reference=calendar_result_reference,
                draft_result_reference=draft_result_reference,
                publication_result_reference=publication_result_reference,
                reset_policy_history=reset_policy_history,
            )
            self._initial_view = updated
            if self._snapshot_publisher is not None:
                self._snapshot_publisher(updated)
            return updated
        except GuestRevisionConflict as error:
            raise WorkflowConflictError("This demo workspace changed in another tab.") from error
        except GuestCommandConflict as error:
            raise WorkflowConflictError("This command was already used for a different action.") from error

    @staticmethod
    def _prefect_output(record: Mapping[str, Any]) -> dict[str, object]:
        return {
            "id": str(record["id"]),
            "nameZh": str(record["nameZh"]),
            "nameEn": record.get("nameEn"),
            "form": str(record["form"]),
            "className": str(record["className"]),
            "roleCode": str(record.get("roleCode", record.get("role"))),
            "historyWeight": float(record.get("historyWeight", 0.0)),
            "historyDuties": int(record.get("historyDuties", 0)),
            "availableDays": GuestWorkspaceAdapter._sorted_days(record.get("availableDays", [])),
            "needsMentoring": bool(record.get("needsMentoring", False)),
            "fixedGeneralDuty": str(record.get("fixedGeneralDuty", "NONE")),
            "remarks": str(record.get("remarks", "")),
            "version": int(record.get("version", 1)),
            "active": bool(record.get("active", True)),
            "fictional": True,
            "createdAt": record.get("createdAt") or "2026-07-01T00:00:00",
            "updatedAt": record.get("updatedAt") or record.get("createdAt") or "2026-07-01T00:00:00",
        }

    @staticmethod
    def _leave_output(
        declaration: Mapping[str, Any],
        prefect: Mapping[str, Any],
    ) -> dict[str, object]:
        return {
            "id": int(declaration["id"]),
            "weekStart": date.fromisoformat(str(declaration["weekStart"])),
            "prefectId": str(declaration["prefectId"]),
            "prefectName": str(prefect["nameZh"]),
            "day": str(declaration["day"]),
            "reason": declaration.get("reason"),
            "version": int(declaration.get("version", 1)),
            "createdAt": _parse_datetime(declaration.get("createdAt")),
            "updatedAt": _parse_datetime(declaration.get("updatedAt")),
        }

    @staticmethod
    def _week_output(week: Mapping[str, Any]) -> dict[str, object]:
        return {
            "id": int(week["id"]),
            "weekStart": date.fromisoformat(str(week["weekStart"])),
            "status": str(week["status"]),
            "version": int(week["version"]),
            "historyPriorityMultiplier": float(week["historyPriorityMultiplier"]),
            "assistAssignmentMode": str(
                week.get("assistAssignmentMode", LEGACY_FIXED_WEEKDAY)
            ),
            "generatedAt": _parse_datetime(week.get("generatedAt")),
            "publishedAt": _parse_datetime(week.get("publishedAt")),
            "withdrawnAt": _parse_datetime(week.get("withdrawnAt")),
            "withdrawalReason": week.get("withdrawalReason"),
            "closedDays": [str(day) for day in week.get("closedDays", [])],
            "dayClosures": [
                dict(row) for row in week.get("dayClosures", [])
            ],
            "slotExceptions": [
                dict(row) for row in week.get("slotExceptions", [])
            ],
        }

    @staticmethod
    def _prefect_record(state: Mapping[str, Any], prefect_id: str) -> dict[str, Any]:
        record = next(
            (row for row in state.get("prefects", []) if str(row["id"]) == prefect_id),
            None,
        )
        if record is None:
            raise WorkflowError("Demo prefect was not found.")
        return record

    @staticmethod
    def _week_record(state: Mapping[str, Any], roster_week_id: int) -> dict[str, Any]:
        from nicegui_app.services.dated_draft_types import reject_dated_draft
        reject_dated_draft(roster_week_id)
        week = next(
            (row for row in state.get("weeks", []) if int(row["id"]) == roster_week_id),
            None,
        )
        if week is None:
            raise WorkflowError("Demo roster week was not found.")
        return week

    @staticmethod
    def _week_by_start(state: Mapping[str, Any], week_start: date) -> dict[str, Any] | None:
        return next(
            (
                row
                for row in state.get("weeks", [])
                if str(row["weekStart"]) == week_start.isoformat()
                and str(row.get("status")) in {"draft", "published"}
            ),
            None,
        )


    @staticmethod
    def _assignment_record(week: Mapping[str, Any], assignment_id: int) -> dict[str, Any]:
        assignment = next(
            (row for row in week.get("assignments", []) if int(row["id"]) == assignment_id),
            None,
        )
        if assignment is None:
            raise WorkflowError("Demo roster assignment was not found.")
        return assignment

    @staticmethod
    def _sorted_assignments(week: Mapping[str, Any]) -> list[dict[str, Any]]:
        post_rank = {
            "ASSIST_IN_CHARGE": 0,
            "ROOM_302": 1,
            "ROOM_303": 2,
            "ROOM_202": 3,
        }
        return sorted(
            week.get("assignments", []),
            key=lambda row: (
                int(SchoolDay[str(row["day"])]),
                post_rank[str(row["postCode"])],
                int(row["slotIndex"]),
            ),
        )

    @staticmethod
    def _next_integer_id(rows: Iterable[Mapping[str, Any]]) -> int:
        return max((int(row["id"]) for row in rows), default=0) + 1

    @staticmethod
    def _next_assignment_id(state: Mapping[str, Any]) -> int:
        return (
            max(
                (
                    int(assignment["id"])
                    for week in state.get("weeks", [])
                    for assignment in week.get("assignments", [])
                ),
                default=0,
            )
            + 1
        )

    @staticmethod
    def _sorted_days(days: Iterable[str]) -> list[str]:
        return sorted((str(day) for day in days), key=lambda day: int(SchoolDay[day]))

    @staticmethod
    def _require_monday(week_start: date) -> None:
        if week_start.weekday() != 0:
            raise WorkflowError("A demo roster week must start on Monday.")

    @staticmethod
    def _validate_prefect_input(prefect_input: PrefectInput) -> None:
        if not is_chinese_display_name(prefect_input.name_zh):
            raise WorkflowError("The authoritative demo prefect display name must be Chinese.")
        if prefect_input.form not in {"F.3", "F.4", "F.5", "F.6"}:
            raise WorkflowError("Form must be F.3, F.4, F.5, or F.6.")
        if not prefect_input.class_name.strip():
            raise WorkflowError("Class is required.")
        if prefect_input.role_code not in {role.value for role in PrefectRole}:
            raise WorkflowError("Role is not recognized.")
        if not prefect_input.available_days and prefect_input.role_code != PrefectRole.HEAD.value:
            raise WorkflowError("At least one available day is required.")
        if any(day not in SchoolDay.__members__ for day in prefect_input.available_days):
            raise WorkflowError("Availability contains an invalid weekday.")
        if len(set(prefect_input.available_days)) != len(prefect_input.available_days):
            raise WorkflowError("Availability contains duplicate weekdays.")
        if (
            prefect_input.fixed_general_duty != "NONE"
            and prefect_input.fixed_general_duty not in SchoolDay.__members__
        ):
            raise WorkflowError("Fixed duty contains an invalid weekday.")
        if (
            prefect_input.role_code == PrefectRole.ASSISTANT_HEAD.value
            and prefect_input.fixed_general_duty != "NONE"
            and prefect_input.fixed_general_duty not in prefect_input.available_days
        ):
            raise WorkflowError("Fixed duty must also be an available weekday.")
        if prefect_input.history_weight < 0 or prefect_input.history_duties < 0:
            raise WorkflowError("History values cannot be negative.")

    @staticmethod
    def _assert_assist_fixed_day_available(
        state: Mapping[str, Any],
        prefect_input: PrefectInput,
        *,
        exclude_prefect_id: str | None = None,
    ) -> None:
        if (
            prefect_input.role_code != PrefectRole.ASSISTANT_HEAD.value
            or prefect_input.fixed_general_duty == "NONE"
        ):
            return
        if any(
            row.get("active", True)
            and str(row.get("roleCode", row.get("role", "")))
            == PrefectRole.ASSISTANT_HEAD.value
            and str(row.get("fixedGeneralDuty", "NONE"))
            == prefect_input.fixed_general_duty
            and str(row.get("id", "")) != exclude_prefect_id
            for row in state.get("prefects", [])
        ):
            raise WorkflowConflictError(
                "Another active Assistant Head Study Prefect already owns this fixed weekday."
            )

    @staticmethod
    def _active_prefects(state: Mapping[str, Any]) -> list[Prefect]:
        return [
            Prefect(
                id=str(row["id"]),
                name=str(row["nameZh"]),
                form=str(row["form"]),
                class_name=str(row["className"]),
                role=PrefectRole(str(row.get("roleCode", row.get("role")))),
                available_days=frozenset(SchoolDay[str(day)] for day in row.get("availableDays", [])),
                history_weight=float(row.get("historyWeight", 0.0)),
                history_duties=int(row.get("historyDuties", 0)),
                needs_mentoring=bool(row.get("needsMentoring", False)),
                fixed_general_duty=str(row.get("fixedGeneralDuty", "NONE")),
                remarks=str(row.get("remarks", "")),
            )
            for row in state.get("prefects", [])
            if row.get("active", True)
        ]

    @staticmethod
    def _leave_days(
        state: Mapping[str, Any],
        week_start: date,
    ) -> dict[str, set[SchoolDay]]:
        leave_days: dict[str, set[SchoolDay]] = defaultdict(set)
        for row in state.get("preGenerationLeave", []):
            if row.get("active", True) and row["weekStart"] == week_start.isoformat():
                leave_days[str(row["prefectId"])].add(SchoolDay[str(row["day"])])
        return leave_days

    def _validate_week_assignments(
        self,
        state: Mapping[str, Any],
        week: Mapping[str, Any],
        *,
        require_complete: bool = True,
    ) -> None:
        domain_rows = []
        for row in week.get("assignments", []):
            if (
                row["status"] != "active" or not row.get("prefectId")
            ) and require_complete:
                raise WorkflowError("A demo draft with missing assignments cannot be published.")
            if row["status"] != "active" or not row.get("prefectId"):
                continue
            domain_rows.append(
                Assignment(
                    day=SchoolDay[str(row["day"])],
                    post=DutyPost[str(row["postCode"])],
                    prefect_id=str(row["prefectId"]),
                    prefect_name=str(row["prefectName"]),
                    weight=float(row["weight"]),
                )
            )
        try:
            validate_assignments(
                domain_rows,
                self._active_prefects(state),
                leave_days=self._guest_legacy_publication_leaves(state, date.fromisoformat(str(week["weekStart"]))),
                closed_days=(
                    SchoolDay[str(day)] for day in week.get("closedDays", [])
                ),
                unavailable_slots=(
                    _parse_cell_key(str(row["cellKey"]))
                    for row in week.get("slotExceptions", [])
                ),
                require_complete=require_complete,
            )
        except RosterPolicyError as error:
            raise WorkflowError(str(error)) from error


    @staticmethod
    def _ensure_history_anchor(prefect: dict[str, Any], state: Mapping[str, Any]) -> None:
        if "historyWeightAnchor" in prefect and "historyDutiesAnchor" in prefect:
            return
        events = [
            event
            for event in state.get("fairnessEvents", [])
            if str(event["prefectId"]) == str(prefect["id"])
        ]
        prefect["historyWeightAnchor"] = round(
            float(prefect.get("historyWeight", 0.0))
            - sum(float(event["delta"]) for event in events),
            4,
        )
        prefect["historyDutiesAnchor"] = int(prefect.get("historyDuties", 0)) - sum(
            int(event["dutyDelta"]) for event in events
        )

    @staticmethod
    def _adjustment_fingerprint(
        roster_week_id: int,
        assignment_id: int,
        replacement_prefect_id: str | None,
        reason: str,
    ) -> str:
        payload = {
            "assignmentId": assignment_id,
            "reason": reason,
            "replacementPrefectId": replacement_prefect_id,
            "rosterWeekId": roster_week_id,
            "schemaVersion": 1,
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _adjustment_result(
        receipt: Mapping[str, Any],
        *,
        idempotent: bool,
    ) -> LeaveAdjustmentResult:
        return LeaveAdjustmentResult(
            roster_week_id=int(receipt["rosterWeekId"]),
            assignment_id=int(receipt["assignmentId"]),
            status=str(receipt["status"]),
            backup_path=None,
            version=int(receipt["version"]),
            idempotent=idempotent,
            original_prefect_name=str(receipt["originalPrefectName"]),
            replacement_prefect_name=(
                str(receipt["replacementPrefectName"])
                if receipt.get("replacementPrefectName")
                else None
            ),
            weight=float(receipt["weight"]),
        )


__all__ = ["DEMO_POLICY_VERSION", "GuestWorkspaceAdapter"]
