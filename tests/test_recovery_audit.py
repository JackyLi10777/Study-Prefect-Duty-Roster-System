"""A new restore entry cannot hide a change to earlier history."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

import pytest

from nicegui_app.access_context import AccessMode, Principal
from nicegui_app.persistence.recovery_evidence import RecoveryEvidenceError, isolated_restore_check
from nicegui_app.services.member_sessions import persistent_session_is_revoked, revoke_persistent_session
from nicegui_app.services.roster_workflow import RosterWorkflow


def test_restore_keeps_earlier_audits_and_denials(tmp_path: Path):
    tmp_path = tmp_path / "學年 100% #1"
    database = tmp_path / "school.sqlite3"
    workflow = RosterWorkflow(database_path=database, backup_dir=tmp_path / "backups", seed_path=None)
    workflow.bootstrap()
    try:
        principal = Principal(AccessMode.MEMBER, "example", session_id="synthetic",
                              expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        revoke_persistent_session(workflow, principal)
        with workflow._session() as session:
            workflow._audit(session, "earlier", None, {"revision": 1})
            session.commit()
        snapshot = workflow.create_verified_maintenance_backup(purpose="offsite_export")
        reviewed = workflow.verify_backup(snapshot)["sha256"]
        with isolated_restore_check(snapshot, database, expected_sha256=reviewed):
            workflow.restore_backup(snapshot, expected_sha256=reviewed)
        assert persistent_session_is_revoked(workflow, principal)

        # Same count and a genuine new restore entry, but different prior content.
        with pytest.raises(RecoveryEvidenceError, match="protected records"):
            with isolated_restore_check(snapshot, database, expected_sha256=reviewed):
                connection = sqlite3.connect(database)
                try:
                    with connection:
                        assert connection.execute(
                            "UPDATE audit_events SET metadata_json = '{}' WHERE event_type = 'earlier'"
                        ).rowcount == 1
                finally:
                    connection.close()
    finally:
        workflow._dispose_database_connections()
