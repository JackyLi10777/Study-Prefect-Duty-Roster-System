"""Install the Windows lock with NiceGUI's built-in JSON backend.

Use a fresh CPython 3.15 x64 venv. The local wheel has the original package
code and licences. Its distribution metadata selects the standard library
backend used by Service Weave. Both wheel hashes are pinned.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import importlib.util
import io
import json
import platform
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
VERSION = "3.17.1"
LOCAL = VERSION + "+swstdjson1"
UPSTREAM = "06760e0b36f75c45d43d990b75fe241e9e723623df119b47ee539c339bcc361d"


def pip(*args: str) -> None:
    subprocess.run(
        [sys.executable, "-I", "-B", "-m", "pip", "--isolated",
         "--disable-pip-version-check", "--no-input", *args],
        check=True, cwd=ROOT,
    )


def rebuild(source: Path) -> None:
    """Reproduce the metadata-only wheel used in the Windows release kit."""
    if hashlib.sha256(source.read_bytes()).hexdigest() != UPSTREAM:
        raise SystemExit("Unexpected upstream NiceGUI wheel.")
    old = f"nicegui-{VERSION}.dist-info/"
    new = f"nicegui-{LOCAL}.dist-info/"
    with ZipFile(source) as archive:
        files = {
            item.filename.replace(old, new, 1): archive.read(item)
            for item in archive.infolist()
            if not item.is_dir() and item.filename != old + "RECORD"
        }

    meta = new + "METADATA"
    headers, gap, body = files[meta].decode().partition("\n\n")
    lines = headers.splitlines()
    removed = [line for line in lines if line.startswith("Requires-Dist: orjson (")]
    if len(removed) != 1 or f"Version: {VERSION}" not in lines:
        raise SystemExit("Unexpected NiceGUI metadata.")
    lines.remove(removed[0])
    lines[lines.index(f"Version: {VERSION}")] = f"Version: {LOCAL}"
    files[meta] = ("\n".join(lines) + gap + body).encode()
    wheel = new + "WHEEL"
    files[wheel] = ("\n".join(
        "Generator: Service Weave local compatibility probe" if line.startswith("Generator: ") else line
        for line in files[wheel].decode().splitlines()
    ) + "\n").encode()
    evidence = {
        "scope": "isolated derivative for dependency replacement validation",
        "upstream": {"name": "nicegui", "version": VERSION,
                     "wheel": source.name, "sha256": UPSTREAM},
        "auditUpstreamRelease": VERSION, "localVersion": LOCAL,
        "removedRequirements": removed, "upstreamPackageCodeModified": False,
    }
    files[new + "serviceweave-provenance.json"] = (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode()
    record = io.StringIO()
    rows = csv.writer(record, lineterminator="\n")
    for name, data in sorted(files.items()):
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.writerow((name, "sha256=" + digest, len(data)))
    rows.writerow((new + "RECORD", "", ""))
    files[new + "RECORD"] = record.getvalue().encode()

    target = source.with_name(f"nicegui-{LOCAL}-py3-none-any.whl")
    # Store entries verbatim so zlib updates cannot change the pinned wheel digest.
    with ZipFile(target, "x", compression=ZIP_STORED) as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_STORED
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev", action="store_true", help="Install the development lock.")
    args = parser.parse_args()
    if (platform.python_implementation() != "CPython" or sys.version_info[:2] != (3, 15)
            or sysconfig.get_platform() != "win-amd64" or sysconfig.get_config_var("Py_GIL_DISABLED")):
        raise SystemExit("Use standard CPython 3.15 for Windows x64.")
    if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        raise SystemExit(r"Run with .\.venv\Scripts\python.exe in this checkout.")
    if importlib.util.find_spec("orjson") or importlib.util.find_spec("nicegui"):
        raise SystemExit("Use a fresh .venv. Existing packages have been left unchanged.")
    lock = "requirements-dev.lock" if args.dev else "requirements.lock"
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        recipe = tmp / "upstream.txt"
        recipe.write_text(f"nicegui=={VERSION} --hash=sha256:{UPSTREAM}\n", encoding="ascii")
        pip("download", "--require-hashes", "--only-binary=:all:", "--no-deps",
            "--dest", directory, "-r", str(recipe))
        rebuild(tmp / f"nicegui-{VERSION}-py3-none-any.whl")
        pip("install", "--require-hashes", "--only-binary=:all:", "--find-links", directory, "-r", lock)
    pip("check")
    print("Service Weave dependencies installed. No site data has been created.")


if __name__ == "__main__":
    main()
