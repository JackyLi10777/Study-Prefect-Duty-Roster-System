"""Explicit local-only Demo contract; never school identity or production authority."""
from dataclasses import dataclass, field
from pathlib import Path
import re
import stat

DEMO_TIMEZONE = "Asia/Hong_Kong"
ROLES = frozenset({"head", "member", "member_counterpart", "teacher", "workspace"})
OWNER = re.compile(r"[0-9a-f]{64}\Z")
CONTEXT = re.compile(r"[0-9a-f]{32}\Z")


def physical_path(value: Path) -> Path:
    if type(value) is not Path and not isinstance(value, Path):
        raise ValueError("Use an explicit absolute Path.")
    if not value.is_absolute() or value.resolve() != value:
        raise ValueError("Demo paths must be absolute and canonical.")
    for part in (value, *value.parents):
        try:
            facts = part.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(facts.st_mode) or getattr(facts, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("Demo refuses reparse paths.")
        if stat.S_ISREG(facts.st_mode) and facts.st_nlink != 1:
            raise ValueError("Demo refuses externally linked files.")
    return value


@dataclass(frozen=True)
class DemoLocalBinding:
    profile: str
    host: str
    port: int
    application_database: Path
    application_backups: Path
    application_logs: Path
    external_delivery: bool = False

    def validate(self, root: Path) -> Path:
        if (self.profile != "local-delivery" or self.host != "127.0.0.1"
                or type(self.port) is not int or not 8081 <= self.port <= 8089
                or self.external_delivery is not False):
            raise ValueError("Demo requires the fixed private local-delivery binding.")
        root = physical_path(root)
        protected = tuple(physical_path(p) for p in (self.application_database,
            self.application_backups, self.application_logs))
        if len(set(protected)) != 3:
            raise ValueError("Application storage identities must be distinct.")
        if any(root == p or root.is_relative_to(p) or p.is_relative_to(root) for p in protected):
            raise ValueError("Demo storage must be disjoint from application storage.")
        return root


@dataclass(frozen=True)
class DemoLimits:
    # Finite engineering defaults, not owner-approved school policy.
    ttl_seconds: int = 1800
    maximum_contexts: int = 4
    maximum_people: int = 40
    maximum_weeks: int = 4
    maximum_import_bytes: int = 65536
    maximum_database_bytes: int = 32 * 1024 * 1024
    maximum_running: int = 2
    maximum_waiting: int = 4
    queue_deadline_seconds: int = 10

    def __post_init__(self):
        bounds = {"ttl_seconds": (30, 3600), "maximum_contexts": (1, 8), "maximum_people": (20, 40),
            "maximum_weeks": (1, 4), "maximum_import_bytes": (1024, 65536),
            "maximum_database_bytes": (1024 * 1024, 64 * 1024 * 1024), "maximum_running": (1, 2),
            "maximum_waiting": (1, 8), "queue_deadline_seconds": (1, 30)}
        for name, (low, high) in bounds.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError("Unsupported Demo resource bound: " + name)


@dataclass(frozen=True)
class DemoLease:
    context_id: str
    generation: int
    role: str
    client_id: str
    owner: str = field(repr=False)
    ticket: str = field(repr=False)


class DemoUnavailable(PermissionError):
    pass


class DemoCapacityError(RuntimeError):
    pass


class DemoCleanupPending(DemoUnavailable):
    pass


class DemoTakeoverRequired(DemoUnavailable):
    def __init__(self, context_id, generation):
        super().__init__("Another page owns this context. Explicit takeover is required.")
        self.expected = (context_id, generation)
