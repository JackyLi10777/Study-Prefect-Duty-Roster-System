"""Two explicit draft models share publication/transaction consumers."""
from . import dated_draft as weekly
from . import cp_draft as cp


def draft_kind(draft):
    return "custom" if draft.custom is not None else draft.schedule.mode.value


def validate_draft(draft, *, live_limits=False):
    return cp.validate_cp_draft(draft) if isinstance(draft, cp.CpDraft) else weekly.validate_draft(draft, live_limits=live_limits)


def edit_draft(draft, changes, **live_inputs):
    if isinstance(draft, cp.CpDraft):
        live_inputs.pop("ordinary_history", None)
    return cp.edit_cp_draft(draft, changes, **live_inputs) if isinstance(draft, cp.CpDraft) else weekly.edit_draft(draft, changes, **live_inputs)


def encode_draft(draft):
    return cp.encode_cp_draft(draft) if isinstance(draft, cp.CpDraft) else weekly.encode_draft(draft)


def decode_draft(document):
    return decode_draft_with_canonical(document)[0]


def decode_draft_with_canonical(document):
    """Return the validated snapshot and the canonical text proved by its decoder."""
    try:
        raw = weekly._draft_fields(document)
        if type(raw) is not dict or raw.get("mode") not in ("weekly", "cp", "custom"):
            raise weekly.DraftError("Select a supported schedule document mode.")
        profile = raw.get("ruleProfile") if raw["mode"] == "custom" else raw["mode"]
        if profile not in ("weekly","cp"):
            raise weekly.DraftError("A custom schedule needs an explicit rule profile.")
        return cp._decode_cp_fields(raw) if profile == "cp" else weekly._decode_weekly_fields(raw)
    except (TypeError, ValueError, RecursionError) as error:
        raise weekly.DraftError("Invalid schedule draft document.") from error
