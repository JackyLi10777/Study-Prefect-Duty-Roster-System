"""Audit Git privacy boundaries without printing tracked filenames or file contents."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
from typing import Iterable


PROJECT_ROOT = Path(__file__).resolve().parents[1]
_MEDIA_EXTENSIONS = {".m4a", ".mp3", ".ogg", ".wav"}
_IMPORT_EXTENSIONS = {".csv", ".xls", ".xlsx"}
_RELEASE_SOURCE_DIRECTORIES = {
    ".github",
    "cloudflare",
    "design_system",
    "docs",
    "migrations",
    "nicegui_app",
    "packages",
    "scripts",
    "tests",
}
_RELEASE_SOURCE_FILES = {
    ".env.example",
    ".gitattributes",
    ".gitignore",
    "alembic.ini",
    "codex_prompts.md",
    "contributing.md",
    "daily_verses.py",
    "license",
    "notice.md",
    "professional_design_system.md",
    "project_status.md",
    "pyproject.toml",
    "readme-en.md",
    "readme.md",
    "requirements-dev.lock",
    "requirements-dev.txt",
    "requirements.lock",
    "requirements.txt",
    "reset_practice_mode.cmd",
    "school badge (small).png",
    "school badge (square).png",
    "school badge.png",
    "start_practice_mode.cmd",
    "start_sing_yin_roster.cmd",
}
_RELEASE_SOURCE_SUFFIXES = {
    ".cmd",
    ".css",
    ".ini",
    ".ico",
    ".js",
    ".json",
    ".jsonc",
    ".md",
    ".mjs",
    ".png",
    ".ps1",
    ".psm1",
    ".py",
    ".svg",
    ".toml",
    ".ttf",
    ".txt",
    ".webp",
    ".woff2",
    ".yaml",
    ".yml",
}
_REQUIRED_IGNORE_PROBES = {
    "environment": (".env", ".env.local", "worker/.env.local", "worker/.dev.vars.test"),
    "private_key": ("cloudflare/client.key", "tls/origin.pem", "keys/identity.pfx"),
    "local_access": (".npmrc", ".cloudflared/settings.yml", (PurePosixPath("deployment/cloudflare") / "REMOTE_ACCESS_VALUES").as_posix()),
    "browser_session": ("playwright/.auth/owner.json", "storageState.json", "diagnostic.har", "cookies.json", "data/local_secrets/meta.json"),
    "local_evidence": ("output/screen.png", "test-results/trace.json", "runtime/admin-operations/plan.json"),
    "credential_file": ("demo_code2/service_account.json", "demo_code2/JSON 金钥.json"),
    "runtime_database": ("data/runtime/privacy-probe.sqlite3", "copy.db-wal", "roster.sqlite-shm"),
    "backup": ("data/backups/privacy-probe.sqlite3",),
    "support_log": ("logs/app.log",),
    "support_incident": ("data/support/inbox/INC-20990101-1234ABCD/manifest.json", "support/inbox/INC-20990101-1234ABCD/manifest.json"),
    "generated_document": ("privacy-probe.pdf", "privacy-probe.zip"),
    "operator_import": ("privacy-probe.csv", "privacy-probe.xlsx"),
    "operator_music": ("music/privacy-probe.mp3", "music/custom/privacy-probe.m4a"),
    "operator_preferences": (
        "music/custom-library.json",
        "music/youtube-playlists.json",
        "music/.custom-library.json.lock",
        "music/.youtube-playlists.json.lock",
        ".nicegui/storage.json",
    ),
    "remote_attachment": (".codex-remote-attachments/privacy-probe.bin",),
}


@dataclass(frozen=True)
class RepositoryHygieneReport:
    status: str
    git_repository: bool
    history: str
    tracked_sensitive_count: int
    tracked_sensitive_categories: tuple[str, ...]
    missing_ignore_count: int
    missing_ignore_categories: tuple[str, ...]
    env_example_trackable: bool
    untracked_release_source_count: int


def sensitive_category(raw_path: str) -> str | None:
    """Return a non-identifying category for paths that must never be versioned."""
    normalized = raw_path.replace("\\", "/").lower()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    path = PurePosixPath(normalized)
    if normalized.startswith("archive/fictional-data/") and path.suffix == ".sqlite3":
        # This path is produced only by build_public_archive.py after a
        # quick_check and zero-row guard across every operational roster table.
        return None
    if normalized in {".env.example", "deployment/cloudflare/remote_access_values.example"}:
        return None
    if path.name in {".env", ".dev.vars"} or path.name.startswith((".env.", ".dev.vars.")):
        return "environment"
    if path.suffix in {".pem", ".key", ".pfx", ".p12"}:
        return "private_key"
    if path.name in {"service_account.json", "json 金钥.json", "json 金鑰.json", "credentials.json"} or path.match(
        "client_secret*.json"
    ):
        return "credential_file"
    if (
        path.name in {".npmrc", ".netrc", ".pypirc"}
        or {".cloudflared", ".ssh", ".gh", ".wrangler"}.intersection(path.parts)
        or path.name.startswith("wrangler.local.")
        or normalized.startswith("deployment/cloudflare/remote_access_values")
    ):
        return "local_access"
    if (
        path.name in {"storagestate.json", "storage-state.json", "auth-state.json", "cookies.json", "cookies.txt"}
        or path.match("cookies-*.json")
        or any(part.endswith("_secrets") for part in path.parts[:-1])
        or path.suffix == ".har"
        or "playwright/.auth/" in normalized
    ):
        return "browser_session"
    if normalized.startswith(("data/runtime/", "data/practice/")):
        return "runtime_database"
    if normalized.startswith(("data/backups/", "backups/")) or path.suffix in {".bak", ".dump", ".bundle"}:
        return "backup"
    if normalized.startswith(("output/", "test-results/", "playwright-report/", "runtime/", "exports/")) or (
        "admin-operations" in path.parts
    ):
        return "local_evidence"
    if normalized.startswith("logs/") or path.suffix in {".log", ".dmp"}:
        return "support_log"
    if normalized.startswith("data/support/") or normalized.startswith("support/"):
        return "support_incident"
    if normalized.startswith(".nicegui/"):
        return "operator_preferences"
    if normalized.startswith(".codex-remote-attachments/"):
        return "remote_attachment"
    if normalized.startswith("local-imports/") or path.suffix in _IMPORT_EXTENSIONS:
        return "operator_import"
    if normalized.startswith("music/custom/") or normalized in {
        "music/custom-library.json",
        "music/youtube-playlists.json",
    }:
        return "operator_preferences"
    if normalized.startswith("music/") and path.suffix in _MEDIA_EXTENSIONS:
        # Root-level audio is the reviewed built-in library. Operator imports
        # remain confined to music/custom and are rejected above.
        return None
    if path.suffix in {".pdf", ".zip"}:
        return "generated_document"
    if ".sqlite3" in path.name or path.suffix in {".db", ".sqlite"} or ".db-" in path.name or ".sqlite-" in path.name:
        return "runtime_database"
    return None


def is_release_source(raw_path: str) -> bool:
    """Return whether an untracked path would be omitted from a source release."""
    normalized = raw_path.replace("\\", "/").lower()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    path = PurePosixPath(normalized)
    if normalized in _RELEASE_SOURCE_FILES:
        return True
    return (
        bool(path.parts)
        and path.parts[0] in _RELEASE_SOURCE_DIRECTORIES
        and path.suffix.lower() in _RELEASE_SOURCE_SUFFIXES
    )


def _git(root: Path, arguments: Iterable[str], *, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *arguments],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as error:
        raise RuntimeError("Git is unavailable for the repository privacy audit.") from error


def _ignored_probes(root: Path) -> set[str]:
    # Ask Git once for all paths. NUL separators preserve spaces and Chinese names.
    paths = [path for group in _REQUIRED_IGNORE_PROBES.values() for path in group]
    paths.extend((".env.example", "deployment/cloudflare/REMOTE_ACCESS_VALUES.example"))
    result = _git(root, ("check-ignore", "--no-index", "-z", "--stdin"), stdin="\0".join(paths) + "\0")
    if result.returncode not in (0, 1):
        raise RuntimeError("Git could not check repository ignore rules.")
    return set(result.stdout.split("\0"))


def audit_repository(root: Path = PROJECT_ROOT) -> RepositoryHygieneReport:
    """Inspect index and ignore behavior; never emit filenames or Git command output."""
    root = root.resolve()
    repository_check = _git(root, ("rev-parse", "--is-inside-work-tree"))
    if repository_check.returncode != 0 or repository_check.stdout.strip().lower() != "true":
        return RepositoryHygieneReport("fail", False, "missing", 0, (), 0, (), False, 0)

    tracked_result = _git(root, ("ls-files", "-z"))
    if tracked_result.returncode != 0:
        return RepositoryHygieneReport("fail", True, "unknown", 0, (), 0, (), False, 0)
    tracked_categories = tuple(
        sorted(
            {
                category
                for raw_path in tracked_result.stdout.split("\0")
                if raw_path and (category := sensitive_category(raw_path)) is not None
            }
        )
    )
    tracked_sensitive_count = sum(
        1 for raw_path in tracked_result.stdout.split("\0") if raw_path and sensitive_category(raw_path) is not None
    )
    untracked_result = _git(root, ("ls-files", "--others", "--exclude-standard", "-z"))
    if untracked_result.returncode != 0:
        return RepositoryHygieneReport("fail", True, "unknown", 0, (), 0, (), False, 0)
    untracked_release_source_count = sum(
        1 for raw_path in untracked_result.stdout.split("\0") if raw_path and is_release_source(raw_path)
    )

    ignored = _ignored_probes(root)
    missing_ignore_categories = tuple(
        sorted(
            category
            for category, probes in _REQUIRED_IGNORE_PROBES.items()
            if any(probe not in ignored for probe in probes)
        )
    )
    env_example_trackable = ".env.example" not in ignored and "deployment/cloudflare/REMOTE_ACCESS_VALUES.example" not in ignored
    history = "present" if _git(root, ("rev-parse", "--verify", "HEAD")).returncode == 0 else "missing"
    status = (
        "pass"
        if (
            history == "present"
            and tracked_sensitive_count == 0
            and untracked_release_source_count == 0
            and not missing_ignore_categories
            and env_example_trackable
        )
        else "fail"
    )
    return RepositoryHygieneReport(
        status,
        True,
        history,
        tracked_sensitive_count,
        tracked_categories,
        len(missing_ignore_categories),
        missing_ignore_categories,
        env_example_trackable,
        untracked_release_source_count,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT, help="Repository root to inspect.")
    args = parser.parse_args()
    try:
        report = audit_repository(args.root)
    except RuntimeError:
        report = RepositoryHygieneReport("fail", False, "unknown", 0, (), 0, (), False, 0)
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    return 0 if report.status == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
