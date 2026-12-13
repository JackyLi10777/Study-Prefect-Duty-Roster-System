"""Keep an exact attempted waiver separate from a subsequently edited proposal."""
from dataclasses import dataclass
from nicegui_app.services.command_outcome import failure_outcome


@dataclass(frozen=True)
class WaiverIntent:
    identity: str
    expected_version: int
    fingerprint: str
    command_id: str
    reason: str

    def submit(self, service):
        return service.waive(self.identity, expected_version=self.expected_version,
            fingerprint=self.fingerprint, command_id=self.command_id, reason=self.reason, confirmed=True)


@dataclass
class WaiverAttempt:
    intent: WaiverIntent
    outcome: str = "unsubmitted"
    receipt: dict | None = None

    def completed(self, receipt):
        self.receipt = dict(receipt)
        self.outcome = "committed"

    def failed(self, error):
        evidence = failure_outcome(error)
        if evidence.receipt is not None:
            self.completed(evidence.receipt)
        elif self.outcome != "committed":
            # A rejected retry does not establish the fate of an older lost response.
            self.outcome = "not_committed" if self.outcome != "unknown" and evidence.evidence in {
                "not_started", "not_committed"} else "unknown"
