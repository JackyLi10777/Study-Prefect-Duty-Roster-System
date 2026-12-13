"""Private transaction evidence for an opted-in presentation, never a retry policy."""
from dataclasses import dataclass


@dataclass
class CommandOutcome:
    evidence: str = "not_started"
    receipt: dict | None = None

    def committed(self, receipt, command_id, *, replayed=False, backup_status="pending", backup_policy_version=1):
        from roster_core.command_backup_policy import receipt_fields
        self.evidence = "committed"
        self.receipt = {**receipt, "commandId": command_id,
                        **receipt_fields(backup_policy_version, backup_status), "replayed": replayed}


def failure_outcome(error):
    value = getattr(error, "_command_outcome", None)
    return value if isinstance(value, CommandOutcome) else CommandOutcome("unknown")
