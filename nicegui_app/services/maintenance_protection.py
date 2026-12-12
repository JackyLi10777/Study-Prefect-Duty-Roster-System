"""Explicit recovery-snapshot purposes, separate from business command policy."""
from collections.abc import Mapping


PROTECTION_VERSION = 1
EVENT_PURPOSES = {
    "maintenance_release_update": "release_update",
    "maintenance_candidate_readiness": "candidate_readiness",
    "maintenance_offsite_export": "offsite_export",
    "pre_restore": "restore",
    "backup_restored": "restore",
}
PROTECTION_FIELDS = frozenset(("maintenanceProtectionVersion", "maintenancePurpose"))


def protection_fields(event_type: str, purpose: str) -> dict[str, object]:
    if type(purpose) is not str or EVENT_PURPOSES.get(event_type) != purpose:
        raise ValueError("Unsupported maintenance protection purpose/event.")
    return {"maintenanceProtectionVersion": PROTECTION_VERSION, "maintenancePurpose": purpose}


def protection_is_valid(manifest: Mapping) -> bool:
    present = PROTECTION_FIELDS.intersection(manifest)
    if not present:
        # Older manifests retain their original verification contract. An event
        # introduced by this protocol must never masquerade as a legacy one.
        return manifest.get("eventType") not in (
            "maintenance_release_update", "maintenance_candidate_readiness",
            "maintenance_offsite_export")
    return (
        present == PROTECTION_FIELDS
        and type(manifest["maintenanceProtectionVersion"]) is int
        and manifest["maintenanceProtectionVersion"] == PROTECTION_VERSION
        and type(manifest["maintenancePurpose"]) is str
        and type(manifest.get("eventType")) is str
        and EVENT_PURPOSES.get(manifest["eventType"]) == manifest["maintenancePurpose"]
        and manifest.get("rosterWeekId") is None
    )
