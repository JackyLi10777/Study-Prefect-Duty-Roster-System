"""Page-owned attempted settings command, detached from later editable fields."""
from dataclasses import dataclass
import json
from nicegui_app.services.command_outcome import failure_outcome
from roster_core.member_profile_settings import canonical, validate_settings_receipt


@dataclass
class SettingAttempt:
    operation: str
    review_json: str
    fingerprint: str
    command_id: str
    outcome: str = 'unsubmitted'
    receipt: dict | None = None
    recovering: bool = False

    @property
    def review(self):
        return json.loads(self.review_json)

    def started(self):
        self.recovering = self.outcome == 'unknown'
        self.outcome = 'in_flight'

    def completed(self, result):
        validate_settings_receipt(result, self.operation, self.review, self.command_id)
        self.receipt = json.loads(canonical(result))
        self.outcome = 'committed'

    def failed(self, error):
        evidence = failure_outcome(error)
        if evidence.receipt is not None:
            try:
                self.completed(evidence.receipt)
            except ValueError:
                if self.outcome != 'committed':
                    self.outcome = 'unknown'
        elif self.outcome != 'committed':
            self.outcome = ('not_committed' if self.outcome != 'unknown' and not self.recovering
                and evidence.evidence in ('not_started', 'not_committed') else 'unknown')
