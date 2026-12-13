"""Two explicit draft models share publication/transaction consumers."""
import json

from roster_policy.policy_codec import _unique_object, _reject_nonfinite
from . import dated_draft as weekly
from . import cp_draft as cp


def draft_kind(draft):
    return "custom" if draft.custom is not None else draft.schedule.mode.value


def validate_draft(draft):
    return cp.validate_cp_draft(draft) if isinstance(draft, cp.CpDraft) else weekly.validate_draft(draft)


def edit_draft(draft, changes, **live_inputs):
    if isinstance(draft, cp.CpDraft):
        live_inputs.pop("ordinary_history", None)
    return cp.edit_cp_draft(draft, changes, **live_inputs) if isinstance(draft, cp.CpDraft) else weekly.edit_draft(draft, changes, **live_inputs)


def encode_draft(draft):
    return cp.encode_cp_draft(draft) if isinstance(draft, cp.CpDraft) else weekly.encode_draft(draft)


def decode_draft(document):
    try:
        raw = json.loads(document, object_pairs_hook=_unique_object, parse_constant=_reject_nonfinite)
        if type(raw) is not dict or raw.get("mode") not in ("weekly", "cp", "custom"):
            raise weekly.DraftError("Select a supported schedule document mode.")
        profile = raw.get("ruleProfile") if raw["mode"] == "custom" else raw["mode"]
        if profile not in ("weekly","cp"):
            raise weekly.DraftError("A custom schedule needs an explicit rule profile.")
        return cp.decode_cp_draft(document) if profile == "cp" else weekly.decode_draft(document)
    except (TypeError, ValueError, RecursionError) as error:
        raise weekly.DraftError("Invalid schedule draft document.") from error
