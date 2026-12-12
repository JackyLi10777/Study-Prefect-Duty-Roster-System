"""Private opt-in result evidence for the existing dated draft command owners."""
from dataclasses import dataclass

from nicegui_app.services.command_outcome import CommandOutcome
from nicegui_app.services.dated_draft_types import DatedDraftCommandResult


@dataclass
class _DatedCommandOutcome(CommandOutcome):
    result: DatedDraftCommandResult | None = None

    def record_guest(self, result):
        """Capture a verified Guest registry result without a durable backup policy."""
        if (not isinstance(result, DatedDraftCommandResult)
                or result.backup_status != "not_applicable"
                or result.backup_policy_version is not None):
            raise ValueError("Guest outcomes require a result with no applicable backup policy.")
        receipt = {"scheduleId": result.snapshot.schedule_id, "version": result.snapshot.version,
                   "commandId": result.command_id, "backupStatus": "not_applicable", "replayed": result.replayed}
        self.receipt = receipt
        self.result = result
        self.evidence = "committed"

    def record(self, receipt, command_id, snapshot, *, replayed, backup_status="pending", backup_policy_version=1):
        self.committed(receipt, command_id, replayed=replayed, backup_status=backup_status,
                       backup_policy_version=backup_policy_version)
        self.result = DatedDraftCommandResult(command_id, snapshot, backup_status, replayed,
                                            2 if backup_policy_version == 2 else None)
