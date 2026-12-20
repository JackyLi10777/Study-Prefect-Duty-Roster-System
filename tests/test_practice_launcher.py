"""Practice must neither inherit a school site nor direct writes to it."""

import os

import pytest

from nicegui_app import application_mode, config
from nicegui_app.deployment import DeploymentSettings
from scripts.start_practice import configure_practice


def test_practice_ignores_settings_inherited_from_the_shell(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(os, "environ", {
        "SING_YIN_DATABASE_PATH": str(root / "elsewhere.sqlite3"),
        "SING_YIN_HOST": "0.0.0.0", "SING_YIN_REMOTE_ACCESS_ENABLED": "1",
        "MEMBER_ACCESS_ENABLED": "1", "NICEGUI_STORAGE_PATH": "elsewhere",
        "SMTP_HOST": "mail.example.invalid", "PATH": "keep",
    })
    configure_practice(root, open_browser=False)
    practice = root / "data" / "practice"
    monkeypatch.setattr(config, "PRACTICE_DATA_DIR", practice)
    monkeypatch.setattr(application_mode, "PRACTICE_DATA_DIR", practice)
    mode = application_mode.current_application_mode()
    assert mode.is_practice and mode.database_path == practice / "runtime" / "practice.sqlite3"
    assert mode.backup_dir == practice / "backups"
    assert mode.log_dir == practice / "logs"
    assert config.support_directory() == practice / "support"
    deployment = DeploymentSettings.from_environment()
    assert (deployment.host, deployment.port, deployment.remote_access_enabled) == ("127.0.0.1", 8090, False)
    assert not {"MEMBER_ACCESS_ENABLED", "NICEGUI_STORAGE_PATH", "SMTP_HOST"}.intersection(os.environ)
    assert os.environ["PATH"] == "keep"
    assert os.environ["SING_YIN_OPEN_BROWSER"] == "0"


@pytest.mark.parametrize("entry", [".env", "data/runtime"])
def test_practice_leaves_a_configured_checkout_untouched(tmp_path, entry):
    existing = tmp_path / entry
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.touch()
    with pytest.raises(SystemExit, match="separate clone"):
        configure_practice(tmp_path, open_browser=True)
    assert existing.exists()
    assert not (tmp_path / "data" / "practice").exists()
