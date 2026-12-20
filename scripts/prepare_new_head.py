"""Create and check a new, empty, local Service Weave site on Windows."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUMMARY_TABLES = (
    "prefects", "team_memberships", "member_accounts", "login_identities",
    "roster_weeks", "roster_assignments", "dated_draft_current", "publication_current",
    "member_exchanges",
)


def reserve_runtime(root: Path) -> None:
    data = root / "data"
    if data.resolve() != data or not data.is_dir():
        raise SystemExit("Use a fresh clone with a local data folder.")
    if any(os.path.lexists(root / name) for name in (".env", "data/backups", "data/practice", "data/support", "logs")):
        raise SystemExit("This folder already contains site settings or data. Use a new clone. Nothing was changed.")
    # Two installers can pass the checks together. Only one may initialise the site.
    try:
        (data / "runtime").mkdir()
    except FileExistsError:
        raise SystemExit("This folder already contains a site or setup is in progress. Keep it intact.") from None


def check_empty_site(database: Path) -> dict:
    from nicegui_app.persistence.database import required_database_tables
    from nicegui_app.persistence.recovery_evidence import is_empty_business_baseline

    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
            raise SystemExit("Check the new database before proceeding.")
        # Include tables created directly by migrations, such as notification delivery.
        tables = {name for name, in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
        )}
        required = required_database_tables()
        if tables != required:
            raise SystemExit("Unexpected database layout. Keep this folder for review.")
        counts = {
            name: db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            for name in required - {"alembic_version"}
        }
    if not is_empty_business_baseline(database, counts):
        raise SystemExit("The site contains records or a different team. Keep this folder for review.")
    counts.pop("teams")  # The default team is checked separately from the empty data tables.
    return {"checkedDataTables": len(counts), "counts": {name: counts[name] for name in SUMMARY_TABLES}}


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        raise SystemExit(r"Use .\.venv\Scripts\python.exe from this checkout.")
    os.chdir(ROOT)
    site_settings = ("SING_YIN_", "MEMBER_", "NICEGUI_", "ORIGIN_PRINCIPAL_", "SMTP_")
    if any(k == "AUTH_EPOCH" or k.startswith(site_settings) for k in os.environ):
        raise SystemExit("Start in a clean shell without site settings.")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    reserve_runtime(ROOT)

    # Only this process uses these settings. No school login or external service is provisioned.
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1", SING_YIN_APP_MODE="official",
        SING_YIN_DEPLOYMENT_MODE="local", SING_YIN_HOST="127.0.0.1", SING_YIN_PORT=str(port),
        SING_YIN_OPEN_BROWSER="0", SING_YIN_REMOTE_ACCESS_ENABLED="0",
        SING_YIN_RELEASE_PROFILE="internal", MEMBER_ACCESS_ENABLED="1",
        SING_YIN_REQUIRE_GATEWAY_PRINCIPAL="1", SING_YIN_LOCAL_MAINTENANCE="0",
        SING_YIN_UNIFIED_GUEST="0", SING_YIN_PUBLIC_ROSTER_VIEWER_ENABLED="0",
    )
    sys.path.insert(0, str(ROOT))
    from nicegui_app.launcher import configure_nicegui_storage_path

    configure_nicegui_storage_path()
    from nicegui import app, background_tasks
    from nicegui_app.config import DEFAULT_DATABASE_PATH
    from nicegui_app.main import run
    import httpx

    verified = False

    async def check() -> None:
        nonlocal verified
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                for _ in range(50):
                    try:
                        ready = await client.get("/readyz")
                        break
                    except httpx.ConnectError:
                        await asyncio.sleep(0.1)
                else:
                    raise RuntimeError("The local server did not start.")
                home = await client.get("/")
                if (ready.status_code != 200 or ready.json().get("writeReady") is not True
                        or home.status_code != 403 or "Sign in required" not in home.text):
                    raise RuntimeError("Readiness or sign-in check failed.")
                verified = True
        finally:
            app.shutdown()

    app.on_startup(lambda: background_tasks.create(check()))
    run()
    if not verified:
        raise SystemExit("Local check incomplete. Keep this folder for review.")
    summary = check_empty_site(DEFAULT_DATABASE_PATH)
    print(json.dumps({"state": "LOCAL_EMPTY", "writeReady": True, "anonymousHome": 403, **summary}))
    print("The local check has stopped. School sign-in and live access still need to be configured.")


if __name__ == "__main__":
    main()
