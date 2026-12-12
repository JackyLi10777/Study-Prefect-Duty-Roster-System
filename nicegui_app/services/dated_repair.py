"""Read-only proposal seam; the existing editor/command path owns application."""
from dataclasses import dataclass

from roster_core.repair import RepairResult, repair_draft
from roster_core.schedule_draft import edit_draft
from nicegui_app.services.dated_draft_types import DatedDraftSnapshot


@dataclass(frozen=True)
class DatedRepairPreview:
    snapshot: DatedDraftSnapshot
    result: RepairResult


def preview_repair(snapshot, *, people, leaves, occupied, history=None, changes=None, locks=None, exclusions=(), editable_keys=None, ordinary_history=None):
    # Page changes are checked against the reviewed source. Live inputs may
    # invalidate the old occupants: repairing those is the purpose of this seam.
    draft = edit_draft(snapshot.draft, changes or {}, locks=locks)
    return DatedRepairPreview(snapshot, repair_draft(draft,people=people,leaves=leaves,
        occupied=occupied,history=history,exclusions=exclusions,editable_keys=editable_keys,
        **({"ordinary_history": ordinary_history} if ordinary_history is not None else {})))
