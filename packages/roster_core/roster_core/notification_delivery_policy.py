"""Frozen delivery classification; in-app notices and security actions are untouched."""
import hashlib
import json

OPERATION = "notification_delivery_excluded"
POLICY_AUDIT = "notification_delivery_policy_recorded"
POLICIES = frozenset({"legacy", "internal-only-v1", "identity-notice-v1", "synthetic-v1", "local-synthetic-smtp-v1"})
EXCHANGE_KINDS = frozenset({"WAITING_RECIPIENT", "WAITING_HEAD", "AWAITING_PUBLICATION", "APPLIED", "DECLINED",
    "CANCELLED", "EXPIRED", "INVALIDATED", "NEEDS_RECONFIRMATION", "DEADLINE_EXTENDED"})
RECIPROCAL_KINDS = frozenset({"WAITING_RETURN", "RETURN_PROPOSED", "RETURN_EFFECTIVE", "FULFILLED", "UNFULFILLED",
    "WAIVED", "CANCELLED", "NEEDS_COORDINATION"})
DUTY_KINDS = frozenset({"roster_published", "roster_revised", "roster_withdrawn", "roster_republished",
    "availability_changed", "dated_availability_changed", "team_availability_changed", "availability_reduction_pending",
    "availability_reduction_approved", "availability_reduction_rejected", "availability_reduction_withdrawn",
    "availability_review_required", "exchange_review_required", "exchange_publication_pending", "team_arrangement_changed",
    "exchange_deadline_extended", "membership_enrolled", "team_membership_changed", "membership_ended",
    "membership_ended_with_adjustments", "departure_impacts_resolved", "system_occupancy_exception",
    "system_obligation_waived", "obligation_ownership_corrected", "phase_b_synthetic_received"})
IDENTITY_KINDS = frozenset({"suspend", "resume", "disable_login", "enable_login", "add_login", "login_transfer_prepared",
    "login_transfer_cancelled", "login_transfer_completed", "identity_correction"})


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def decode(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate delivery policy field.")
            result[key] = value
        return result
    def nonfinite(_):
        raise ValueError("Non-finite delivery policy field.")
    if type(raw) is not str:
        raise ValueError("Expected stored delivery JSON.")
    return json.loads(raw, object_pairs_hook=unique, parse_constant=nonfinite)


def intent(raw):
    value = decode(raw)
    if (type(value) is not dict or set(value) != {"schema", "eventId", "personId", "notices", "action"}
            or value["schema"] != "service-weave.delivery-intent/1" or value["action"] != "open_private_inbox"
            or any(type(value[key]) is not str or not value[key] for key in ("eventId", "personId"))
            or type(value["notices"]) is not list or not value["notices"] or canonical(value) != raw):
        raise ValueError("Invalid frozen delivery intent.")
    refs = []
    for row in value["notices"]:
        if (type(row) is not list or len(row) != 4 or any(type(row[i]) is not str or not row[i] for i in (0, 1, 3))
                or type(row[2]) is not int or not 1 <= row[2] <= 2**63-1):
            raise ValueError("Invalid frozen notice reference.")
        refs.append(tuple(row))
    if refs != sorted(set(refs)):
        raise ValueError("Duplicate or unsorted frozen notice references.")
    return value


def classify(raw):
    value = intent(raw)
    kinds = set()
    for scope, _, _, kind in value["notices"]:
        if ((scope == "exchange" and kind in EXCHANGE_KINDS) or (scope == "reciprocal" and kind in RECIPROCAL_KINDS)
                or (scope == "person" and kind in DUTY_KINDS)):
            kinds.add("duty")
        elif scope == "person" and kind in IDENTITY_KINDS:
            kinds.add("identity-informational")
        else:
            kinds.add("unknown")
    if "unknown" in kinds:
        return "unknown"
    return "mixed" if len(kinds) != 1 else next(iter(kinds))


def creation_policy(raw):
    # No product configuration enables synthetic-v1. That retained capability
    # is exercised only by explicitly labelled test-side selector patches.
    return "identity-notice-v1" if classify(raw) == "identity-informational" else "internal-only-v1"


def normalize_selection(items):
    if type(items) not in (list, tuple) or not 1 <= len(items) <= 100:
        raise ValueError("Review 1–100 exact delivery intents.")
    result = []
    for item in items:
        if type(item) is not dict or set(item) != {"outboxId", "payloadDigest", "sequence"}:
            raise ValueError("Review the exact delivery policy revision.")
        if any(type(item[key]) is not str or len(item[key]) != 64 or any(c not in "0123456789abcdef" for c in item[key])
                for key in ("outboxId", "payloadDigest")):
            raise ValueError("Invalid delivery identity/digest.")
        if type(item["sequence"]) is not int or not 0 <= item["sequence"] < 2**63-1:
            raise ValueError("Invalid delivery policy sequence.")
        result.append((item["outboxId"], item["payloadDigest"], item["sequence"]))
    if len({row[0] for row in result}) != len(result):
        raise ValueError("Duplicate delivery selection.")
    return sorted(result)
