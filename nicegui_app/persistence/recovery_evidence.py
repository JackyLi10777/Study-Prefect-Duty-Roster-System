"""Read-only, payload-private recovery comparison shared by runtime and release tools."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import sqlite3

CURRENT_TABLES = (
    "head_contact_revisions",
    "head_contact_current",
    "membership_classification_revisions",
    "availability_applications",
    "availability_collection_revisions",
    "availability_collection_current",
    "availability_response_revisions",
    "availability_response_current",
    "person_source_mappings",
    "person_corrections",
    "person_merges",
    "team_memberships",
    "login_identities",
    "login_transfers",
    "global_grants",
    "identity_security_events",
    "teacher_reader_current",
    "teacher_reader_revisions",
    "person_notices",
    "prefects",
    "prefect_availability",
    "teams",
    "availability_changes",
    "coordination_sources",
    "coordination_events",
    "membership_departures",
    "fairness_ledger",
    "leave_declarations",
    "school_year_policy_revisions",
    "school_year_policy_current",
    "custom_template_revisions",
    "export_profile_revisions",
    "export_profile_defaults",
    "policy_calendar_revisions",
    "dated_draft_revisions",
    "dated_draft_current",
    "publication_series",
    "publication_revisions",
    "publication_notice_events",
    "publication_current",
    "publication_occupancy",
    "publication_rebuilds",
    "operation_commands",
    "member_emails",
    "member_accounts",
    "availability_reductions",
    "collaboration_policy_revisions",
    "collaboration_policy_current",
    "member_exchanges",
    "exchange_reservations",
    "draft_exchange_reservations",
    "exchange_events",
    "member_notifications",
    "notification_state_history",
    "reciprocal_obligations",
    "reciprocal_events",
)

# Used only with a verified matching prelaunch predecessor release, not as a
# fallback when a current-model table is missing.
LEGACY_REVISIONS = frozenset({"0012", "0013", "0014", "0015", "0016", "0017"})
LEGACY_TABLES = ("prefects", "prefect_availability", "roster_weeks", "roster_assignments",
                 "fairness_ledger", "leave_adjustments", "leave_declarations")

# Exact additive baseline contracts. These are selected only after the caller
# verifies the matching source/revision; an absent table never selects a profile.
_REVISION_EXCLUDED_TABLES = {
    "20261031_data_lifecycle": frozenset({"export_profile_revisions", "export_profile_defaults", "policy_calendar_revisions"}),
    "20261205_export_profiles": frozenset({"policy_calendar_revisions"}),
    "20261205_policy_calendar": frozenset(),
}


class RecoveryEvidenceError(RuntimeError):
    """Recovery facts cannot be read completely or consistently."""


def operational_tables_for_revision(revision: str) -> tuple[str, ...]:
    """A closed revision contract, also usable to compare retained pre-upgrade facts."""
    if type(revision) is not str:
        raise RecoveryEvidenceError("Unsupported recovery evidence revision.")
    if revision in LEGACY_REVISIONS:
        return LEGACY_TABLES
    if revision not in _REVISION_EXCLUDED_TABLES:
        raise RecoveryEvidenceError("Unsupported recovery evidence revision.")
    excluded = _REVISION_EXCLUDED_TABLES[revision]
    return tuple(name for name in CURRENT_TABLES if name not in excluded)


def operational_snapshot(path: Path, *, profile: str = "current", revision: str | None = None,
                         immutable: bool = False) -> tuple[dict[str, int], dict[str, str], int]:
    """Compare current business facts in one read transaction, including WAL.

    Backup obligations, backup runs, member session denials and share/notification delivery state have separate
    recovery semantics; they are not immutable scheduling facts. Fairness
    ledger remains here because manual adjustments still use it. Digests are
    private comparison values, never names/documents copied into a report.
    Member denials use a separately verified monotonic union during restore:
    newer unexpired revocations must survive restoring older business facts.
    Notification intents follow their business facts; newer delivery attempts
    for retained intents and security notices are preserved separately.

    An explicit revision selects its exact supported table projection. Source
    revision verification belongs to the caller; using the old projection on a
    migrated copy allows retention comparison without ignoring a missing table.
    Omitting revision preserves the current/legacy caller contracts.
    Use immutable only for a stopped, self-contained file with sidecars excluded.
    """
    if profile not in {"current", "legacy"}:
        raise RecoveryEvidenceError("Unsupported recovery evidence profile.")
    if revision is None:
        tables = CURRENT_TABLES if profile == "current" else LEGACY_TABLES
    else:
        tables = operational_tables_for_revision(revision)
        if (profile == "legacy") != (revision in LEGACY_REVISIONS):
            raise RecoveryEvidenceError("Unsupported recovery evidence profile for the selected revision.")
    return _table_snapshot(path, tables, immutable=immutable)


# An isolated drill of a fresh copy has stricter equality semantics than a
# live restore, where newer authority must survive an older business snapshot.
_DRILL_TABLES = (
    "attendance_policy_current", "attendance_policy_revisions",
    "attendance_exception_current", "attendance_exception_revisions",
    "data_lifecycle_policy_current", "data_lifecycle_policy_revisions",
    "data_lifecycle_hold_current", "data_lifecycle_hold_revisions",
    "data_lifecycle_disposals", "questionnaire_content_tombstones",
    "member_session_revocations", "external_share_outbox",
    "notification_delivery_policy", "notification_delivery_policy_history",
    "audit_events",
)
_DELIVERY_TABLES = ("notification_outbox", "notification_attempts")


@contextmanager
def isolated_restore_check(source: Path, target: Path, *, expected_sha256: str):
    """Compare a verified export with its isolated, same-schema replacement."""
    _, protected, _ = _table_snapshot(source, _DRILL_TABLES)
    # Startup holds any in-flight SMTP claims as unknown. Compare those
    # settled receipts across restore, never replay them or expect a new lease.
    _, delivery, _ = _table_snapshot(target, _DELIVERY_TABLES)
    yield
    _, restored, _ = _table_snapshot(
        target, _DRILL_TABLES + _DELIVERY_TABLES, restore_sha256=expected_sha256)
    if restored != {**protected, **delivery}:
        raise RecoveryEvidenceError("The isolated restore changed protected records.")


def checkpoint_history_matches(source: Path, target: Path, *, restore_sha256: str | None = None,
                               immutable: bool = False) -> bool:
    """Compare audit and share history while the installed writer is stopped.

    A restore may append one audit identifying the checkpoint. This equality
    check does not apply to live recovery of an older business snapshot.
    """
    tables = ("audit_events", "external_share_outbox")
    _, before, _ = _table_snapshot(source, tables, immutable=immutable)
    _, after, _ = _table_snapshot(target, tables, restore_sha256=restore_sha256, immutable=immutable)
    return before == after


def _table_snapshot(path: Path, tables: tuple[str, ...], *, restore_sha256: str | None = None,
                    immutable: bool = False):
    from sqlalchemy import column, select, table as sql_table
    from sqlalchemy.dialects.sqlite import dialect
    from sqlalchemy.sql.elements import quoted_name

    mode = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    connection = sqlite3.connect(path.resolve().as_uri() + mode, uri=True)
    try:
        connection.execute("BEGIN")
        # The only extra audit must actually refer to this snapshot. Stream
        # the original audit history into the same comparison as other rows.
        appended_id = None
        if restore_sha256 is not None:
            latest = connection.execute(
                "SELECT id, event_type, metadata_json FROM audit_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not latest or latest[1] != "backup_restored" or not _matches_restore(latest[2], restore_sha256):
                raise RecoveryEvidenceError("The isolated restore audit does not identify this snapshot.")
            appended_id = latest[0]
        counts, digests = {}, {}
        for table in tables:  # closed, application-owned table names
            columns = connection.execute("SELECT * FROM pragma_table_info(?)", (table,)).fetchall()
            if not columns:
                raise RecoveryEvidenceError("The recovery snapshot is missing current operational tables.")
            primary = sorted((row for row in columns if row[5]), key=lambda row: row[5])
            relation = sql_table(quoted_name(table, True),
                *(column(quoted_name(row[1], True)) for row in columns))
            query = select(relation).order_by(*(relation.c[row[1]] for row in primary or columns))
            if table == "audit_events" and appended_id is not None:
                query = query.where(relation.c.id != appended_id)
            digest = hashlib.sha256()
            count = 0
            compiled = query.compile(dialect=dialect(paramstyle="named"))
            for row in connection.execute(str(compiled), compiled.params):
                encoded = json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
                digest.update(len(encoded).to_bytes(8, "big"))
                digest.update(encoded)
                count += 1
            counts[table], digests[table] = count, digest.hexdigest()
        audits = int(connection.execute('SELECT COUNT(*) FROM "audit_events"').fetchone()[0])
        return counts, digests, audits
    except (sqlite3.DatabaseError, TypeError, ValueError) as error:
        raise RecoveryEvidenceError("Unable to compare current operational recovery data.") from error
    finally:
        connection.close()


def _matches_restore(metadata: str, expected_sha256: str) -> bool:
    try:
        fields = json.loads(metadata)
    except (TypeError, ValueError):
        return False
    return isinstance(fields, dict) and fields.get("sha256") == expected_sha256


def is_empty_business_baseline(path: Path, counts: dict[str, int]) -> bool:
    """Admit only the exact application-owned team seeded by the fresh schema.

    Team facts remain in recovery comparisons. This is not a table exclusion:
    another team, a renamed team, or any operational row still fails closed.
    Callers own the unpublished candidate path and its initialization lock.
    """
    if counts.get("teams") != 1 or any(value for name, value in counts.items() if name != "teams"):
        return False
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return connection.execute('SELECT id, name FROM teams').fetchall() == [("study_prefects", "Study Prefects")]
    finally:
        connection.close()
