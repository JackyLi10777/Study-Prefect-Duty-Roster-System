"""Frozen command backup policy, separate from business commit outcomes."""
from dataclasses import dataclass
from pathlib import Path

LEGACY = 1
NOT_REQUIRED = 2


def policy_version(value):
    if type(value) is not int or value not in (LEGACY, NOT_REQUIRED):
        raise ValueError("Unsupported command backup policy.")
    return value


def receipt_fields(version, status):
    version = policy_version(version)
    if version == NOT_REQUIRED:
        if status != "not_required":
            raise ValueError("A no-backup command cannot claim a verified or pending snapshot.")
        return {"backupStatus": "not_required", "backupPolicyVersion": NOT_REQUIRED}
    if status not in ("verified", "pending"):
        raise ValueError("A legacy command still requires its recovery disposition.")
    return {"backupStatus": status}


def receipt_backup_valid(value):
    if type(value) is not dict:
        return False
    try:
        version = value.get("backupPolicyVersion", LEGACY)
        expected = receipt_fields(version, value.get("backupStatus"))
        return (all(value.get(k) == v and type(value.get(k)) is type(v) for k,v in expected.items())
            and (version == NOT_REQUIRED or "backupPolicyVersion" not in value))
    except ValueError:
        return False


def typed_backup_valid(status, version, *, allow_guest=False):
    if allow_guest and status == "not_applicable":
        return version is None
    value = {"backupStatus": status}
    if version is not None:
        value["backupPolicyVersion"] = version
    return receipt_backup_valid(value)


@dataclass(frozen=True)
class BackupDisposition:
    version: int
    status: str
    path: Path | None = None

    def __post_init__(self):
        receipt_fields(self.version, self.status)
        if ((self.status == "verified" and not isinstance(self.path, Path))
                or (self.status != "verified" and self.path is not None)):
            raise ValueError("Only an actual verified snapshot has a recovery path.")

    def fields(self):
        return receipt_fields(self.version, self.status)
