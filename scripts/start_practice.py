"""Run the sample roster on this computer, keeping settings in this process."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def configure_practice(root: Path, *, open_browser: bool) -> None:
    if any(os.path.lexists(root / name) for name in (".env", "data/runtime", "data/backups", "data/support")):
        raise SystemExit("This folder contains site settings or data. Use a separate clone for practice.")

    practice = root / "data" / "practice"
    paths = {
        "SING_YIN_DATABASE_PATH": practice / "runtime" / "practice.sqlite3",
        "SING_YIN_BACKUP_DIR": practice / "backups",
        "SING_YIN_LOG_DIR": practice / "logs",
        "SING_YIN_SUPPORT_DIR": practice / "support",
    }
    storage = (practice / "runtime" / "nicegui-storage", practice / "runtime" / ".nicegui-storage-secret")
    if any(path.resolve() != path for path in (*paths.values(), *storage)):
        raise SystemExit("Practice storage must be inside this checkout. Use a folder without linked data paths.")

    # Discard settings inherited from a school site or a previous manual launch.
    for key in list(os.environ):
        if key == "AUTH_EPOCH" or key.startswith(("SING_YIN_", "MEMBER_", "NICEGUI_", "ORIGIN_PRINCIPAL_", "SMTP_")):
            del os.environ[key]
    os.environ.update({key: str(path) for key, path in paths.items()})
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1", SING_YIN_APP_MODE="practice",
        SING_YIN_DEPLOYMENT_MODE="local", SING_YIN_HOST="127.0.0.1", SING_YIN_PORT="8090",
        SING_YIN_OPEN_BROWSER="1" if open_browser else "0",
        SING_YIN_LOCAL_MAINTENANCE="1", SING_YIN_REMOTE_ACCESS_ENABLED="0",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Leave the browser closed.")
    args = parser.parse_args()
    if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        raise SystemExit(r"Use .\.venv\Scripts\python.exe from this checkout.")

    os.chdir(ROOT)
    configure_practice(ROOT, open_browser=not args.no_browser)
    sys.path.insert(0, str(ROOT))
    from nicegui_app.launcher import run

    print("Starting practice at http://127.0.0.1:8090/  |  Press Ctrl+C to stop.", flush=True)
    run()


if __name__ == "__main__":
    main()
