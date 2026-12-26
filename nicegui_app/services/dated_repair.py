"""Read-only proposal seam; the existing editor/command path owns application."""
from dataclasses import dataclass
import hashlib

from roster_core.repair import RepairResult, repair_draft
from roster_core.schedule_draft import encode_draft, stage_draft
from nicegui_app.services.dated_draft_types import DatedDraftSnapshot


@dataclass(frozen=True)
class DatedRepairPreview:
    snapshot: DatedDraftSnapshot
    result: RepairResult

    def matches_editor(self, editor):
        if editor.snapshot != self.snapshot:
            return False
        # Compare the same saved source and pending edits as preview_repair.
        # A refreshed candidate also carries live totals, which are ranking inputs.
        source = stage_draft(self.snapshot.draft, editor.pending, locks=editor.locks)
        return hashlib.sha256(encode_draft(source).encode("utf-8")).hexdigest() == self.result.source_digest


def preview_repair(snapshot, *, people, leaves, occupied, history=None, changes=None, locks=None, exclusions=(), editable_keys=None, **ranking):
    # Page changes are checked against the reviewed source. Live inputs may
    # invalidate the old occupants: repairing those is the purpose of this seam.
    if getattr(snapshot.draft, "ordinary_history", None) is not None and ranking.get("ordinary_history") is None:
        ranking["ordinary_history"] = snapshot.draft.ordinary_history
    draft = stage_draft(snapshot.draft, changes or {}, locks=locks)
    return DatedRepairPreview(snapshot, repair_draft(draft,people=people,leaves=leaves,
        occupied=occupied,history=history,exclusions=exclusions,editable_keys=editable_keys,
        **ranking))
