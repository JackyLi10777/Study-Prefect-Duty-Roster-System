"""The fixed local-release entrypoint; artifact admission precedes business imports."""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import secrets
import sys

CONTRACT = Path("C:/ExampleRosterHost/local-release/local-delivery-contract.json")


def _environment(contract, secret):
    # The installer authenticates the exact .env; ambient task/provider values
    # never select another identity profile, database, public listener or sender.
    for name in tuple(os.environ):
        if name.startswith(("SING_YIN_", "ORIGIN_PRINCIPAL_", "SMTP_")) or name in {"MEMBER_ACCESS_ENABLED", "AUTH_EPOCH"}:
            del os.environ[name]
    from nicegui_app.local_identity_provider import derive
    origin = "http://127.0.0.1:" + str(contract["port"])
    os.environ.update({
        "SING_YIN_APP_MODE": "official", "SING_YIN_DEPLOYMENT_MODE": "local",
        "SING_YIN_HOST": "127.0.0.1", "SING_YIN_PORT": str(contract["port"]),
        "SING_YIN_PUBLIC_URL": origin, "SING_YIN_RELEASE_PROFILE": "internal",
        "SING_YIN_LOCAL_MAINTENANCE": "0", "SING_YIN_OPEN_BROWSER": "false",
        "MEMBER_ACCESS_ENABLED": "1", "SING_YIN_REQUIRE_GATEWAY_PRINCIPAL": "1",
        "SING_YIN_UNIFIED_GUEST": "0", "SING_YIN_PUBLIC_ROSTER_VIEWER_ENABLED": "0",
        "SING_YIN_REMOTE_ACCESS_ENABLED": "false", "SING_YIN_CLOUDFLARE_ACCESS_AUD": "",
        "SING_YIN_CLOUDFLARE_TEAM_DOMAIN": "", "SING_YIN_PUBLIC_HOSTNAME": "",
        "SING_YIN_CLOUDFLARE_PROTECT_WITH_ACCESS": "false", "SING_YIN_CLOUDFLARE_PRIVATE_WARP": "false",
        "SING_YIN_CLOUDFLARE_PRIVATE_HOSTNAME": "", "SING_YIN_DATABASE_PATH": contract["databasePath"],
        "SING_YIN_BACKUP_DIR": contract["backupDirectory"], "SING_YIN_LOG_DIR": contract["logDirectory"],
        "SING_YIN_SUPPORT_DIR": contract["supportDirectory"], "SING_YIN_ATTENDANCE_CONTEXT": "local_synthetic",
        "SING_YIN_DATA_LIFECYCLE_CONTEXT": "local_synthetic",
        "SING_YIN_STORAGE_SECRET": derive(secret, "nicegui-storage").hex(),
        "ORIGIN_PRINCIPAL_SECRET": derive(secret, "origin-signing").hex(),
        "ORIGIN_PRINCIPAL_KID": "local-delivery-v1", "AUTH_EPOCH": "1",
    })


def _secret(contract):
    from nicegui_app.local_identity_provider import plain_file
    directory = Path(contract["secretDirectory"])
    path = directory / "local-provider.key"
    if not path.exists():
        if any((directory / name).exists() for name in ("local-synthetic-identities.json", "local-bootstrap.started",
                "local-bootstrap-complete.json", "local-sessions.json")):
            raise PermissionError("Existing local state is missing its original protected secret.")
        for parent in (directory, *directory.parents):
            info = parent.lstat()
            if parent.is_symlink() or not parent.is_dir() or getattr(info, "st_file_attributes", 0) & 0x400:
                raise PermissionError("Qualified ordinary secret directories are required.")
        with path.open("xb") as stream:
            stream.write(secrets.token_bytes(64))
            stream.flush()
            os.fsync(stream.fileno())
    path = plain_file(path)
    if path.stat().st_size != 64:
        raise PermissionError("The original protected local secret is incomplete.")
    return path.read_bytes()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fixed synthetic LOCAL_RELEASE entrypoint")
    parser.add_argument("--contract", required=True)
    args = parser.parse_args(argv)
    if Path(args.contract) != CONTRACT:
        parser.error("Only the fixed installed local application contract is accepted.")
    try:
        # This module is stdlib-only up to this exact call. The existing M4
        # consumer proves the real service SID, protected base/venv, full source,
        # kit/RECORDs, physical target paths and bound immutable evidence.
        from scripts.windows_local_release import verify_local_application_contract
        contract = verify_local_application_contract(args.contract)
        # Add the verified directory without running site.addsitedir or .pth code.
        sys.path.append(str(Path(contract["bundleRoot"]) / ".venv" / "Lib" / "site-packages"))
        os.chdir(contract["bundleRoot"])
        from nicegui_app.process_lock import acquire_origin_process_lock
        lease = acquire_origin_process_lock(Path(contract["databasePath"]))
        try:
            secret = _secret(contract)
            _environment(contract, secret)
            # NiceGUI import must stay behind the exact admitted mutable path.
            os.environ["NICEGUI_STORAGE_PATH"] = str(Path(contract["databasePath"]).parent / "nicegui-storage")
            from nicegui_app.local_delivery_runtime import run_local
            run_local(contract, secret)
        finally:
            lease.release()
        return 0
    except (OSError, ValueError, RuntimeError, PermissionError) as error:
        # Fixed code only: native/provider exception messages may include paths,
        # login evidence, secrets or data. Original process exit is still failure.
        print("LOCAL_RELEASE_STARTUP_REFUSED:" + type(error).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
