"""A stopped synthetic workspace can be reclaimed once a file lock clears."""
from pathlib import Path

import pytest

from nicegui_app.demo_contract import DemoCleanupPending, DemoLocalBinding
from nicegui_app.services.demo_workspace import DemoRegistry


def binding(tmp_path):
    return DemoLocalBinding("local-delivery", "127.0.0.1", 8081,
        tmp_path / "application" / "runtime" / "application.sqlite3",
        tmp_path / "application" / "backups", tmp_path / "application" / "logs")


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMBER_ACCESS_ENABLED", "1")
    monkeypatch.delenv("SING_YIN_INITIAL_HEAD_SUBJECT", raising=False)
    registry = DemoRegistry(tmp_path / "demo", binding=binding(tmp_path))
    yield registry
    result = registry.close()
    assert result["cleanupComplete"], result


@pytest.mark.parametrize("locked", ["sandbox.sqlite3", "directory"])
def test_demo_reopen_retries_only_verified_stopped_cleanup(demo, monkeypatch, locked):
    lease = demo.open(demo.new_owner(), "cleanup-client")
    directory = demo._contexts[lease.context_id].directory
    marker = directory / "DEMO_CONTEXT.json"
    original = marker.read_bytes()
    iterdir, unlink, rmdir = Path.iterdir, Path.unlink, Path.rmdir

    def marker_first(path):
        entries = iterdir(path)
        return iter(sorted(entries, key=lambda item: item != marker)) if path == directory else entries

    def remove(path, *args, **kwargs):
        if path == (directory if locked == "directory" else directory / locked):
            raise PermissionError("Temporary Windows sharing violation")
        return (rmdir if locked == "directory" else unlink)(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", marker_first)
        patch.setattr(Path, "rmdir" if locked == "directory" else "unlink", remove)
        assert demo.stop_context(lease) == {"stopped": True, "cleanupComplete": False}
        assert not demo.alive(lease)
        assert marker.read_bytes() == original
        with pytest.raises(DemoCleanupPending):
            demo.open(lease.owner, "next-client")
        assert marker.read_bytes() == original

    fresh = demo.open(lease.owner, "next-client")
    assert fresh.context_id != lease.context_id and not directory.exists()
    assert not demo.alive(lease) and demo.alive(fresh)
    assert not demo.binding.application_database.exists()
