"""An incoming Head must start without records from an earlier site."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from alembic.config import Config
from alembic.script import ScriptDirectory

from nicegui_app.persistence.database import migrate_database, required_database_tables
from scripts.prepare_new_head import ROOT, SUMMARY_TABLES, check_empty_site, reserve_runtime


def test_only_one_setup_can_claim_a_new_site(tmp_path):
    root = tmp_path.resolve()
    (root / "data").mkdir()
    reserve_runtime(root)
    marker = root / "data/runtime/existing"
    marker.write_bytes(b"keep")
    with pytest.raises(SystemExit, match="setup is in progress"):
        reserve_runtime(root)
    assert marker.read_bytes() == b"keep"


def test_setup_does_not_claim_a_practice_folder(tmp_path):
    root = tmp_path.resolve()
    (root / "data/practice").mkdir(parents=True)
    with pytest.raises(SystemExit, match="new clone"):
        reserve_runtime(root)
    assert not (root / "data/runtime").exists()


def test_checkout_name_with_spaces_keeps_one_migration_directory(tmp_path):
    root = tmp_path / "Head setup"
    root.mkdir()
    ini = root / "alembic.ini"
    ini.write_bytes((ROOT / "alembic.ini").read_bytes())
    config = Config(str(ini))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    locations = ScriptDirectory.from_config(config).version_locations
    assert [Path(location) for location in locations] == [root / "migrations/baseline_versions"]


@pytest.fixture
def site(tmp_path):
    path = tmp_path / "new site.sqlite3"
    migrate_database(path)
    return path


def test_setup_counts_unreported_tables_but_keeps_the_summary_short(site):
    result = check_empty_site(site)
    assert result["checkedDataTables"] == len(required_database_tables() - {"teams", "alembic_version"})
    assert result["counts"] == dict.fromkeys(SUMMARY_TABLES, 0)


@pytest.mark.parametrize("change", [
    "INSERT INTO member_session_revocations VALUES ('" + "a" * 64 + "', 2, 1)",
    "UPDATE teams SET name = 'Another team'",
])
def test_setup_rejects_records_outside_the_summary_without_changing_them(site, change):
    with closing(sqlite3.connect(site)) as db, db:
        db.execute(change)
    original = site.read_bytes()
    with pytest.raises(SystemExit, match="Keep this folder"):
        check_empty_site(site)
    assert site.read_bytes() == original
