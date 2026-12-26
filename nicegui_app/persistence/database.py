"""Database initialization, Alembic migrations, and SQLite connection policy."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import sqlite3

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, event
from sqlalchemy.engine import URL, create_engine
from sqlalchemy.orm import Session, sessionmaker

from nicegui_app.config import DEFAULT_DATABASE_PATH, PROJECT_ROOT, SQLITE_BUSY_TIMEOUT_MS
from nicegui_app.persistence.models import Base
from nicegui_app.persistence import coordination_models  # register the neutral contract tables
from nicegui_app.persistence import notification_delivery_models
from nicegui_app.persistence import attendance_models
from nicegui_app.persistence import data_lifecycle_models
from nicegui_app.persistence import export_profile_models
from nicegui_app.persistence import policy_calendar_models
from nicegui_app.persistence.sql_diagnostics import install_sql_diagnostics
from roster_policy.configurable import ConfigurationError
from roster_policy.policy_codec import decode_weekly_policy, encode_weekly_policy


def policy_storage_is_valid(connection: sqlite3.Connection) -> bool:
    """Validate canonical history and its pointers within the caller's snapshot.

    Empty policy tables are valid before the first school year is initialized.
    No defaulting, repair, schema creation or policy-data migration occurs here.
    """
    try:
        current = {}
        for year, revision in connection.execute("SELECT year_start,revision FROM school_year_policy_current"):
            if (type(year) is not int or not 1 <= year <= 9998 or year in current
                    or type(revision) is not int or not 1 <= revision <= 2**63 - 1):
                return False
            current[year] = revision
        history = {}
        for year, revision, document in connection.execute(
            "SELECT year_start,revision,document FROM school_year_policy_revisions ORDER BY year_start,revision"
        ):
            if (type(year) is not int or not 1 <= year <= 9998
                    or type(revision) is not int or revision != history.get(year, 0) + 1
                    or revision > 2**63 - 1 or type(document) is not str):
                return False
            if encode_weekly_policy(decode_weekly_policy(document)) != document:
                return False
            history[year] = revision
        return history == current
    except (ConfigurationError, sqlite3.Error):
        return False


def _fairness_is_reconciled(connection: sqlite3.Connection) -> bool:
    """Return whether persistent totals equal anchors plus the immutable ledger."""

    discrepancy = connection.execute(
        """
        SELECT 1
        FROM team_memberships AS p
        LEFT JOIN fairness_ledger AS f ON f.prefect_id = p.person_id
        WHERE p.team_id = 'study_prefects' AND p.is_current = 1
        GROUP BY p.membership_id
        HAVING
            ABS(
                (p.history_weight_anchor + COALESCE(SUM(f.delta), 0.0))
                - p.history_weight
            ) > 0.0001
            OR
            (p.history_duties_anchor + COALESCE(SUM(f.duty_delta), 0))
                != p.history_duties
        LIMIT 1
        """
    ).fetchone()
    return discrepancy is None


def _alembic_config(database_path: Path | None = None) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    # ConfigParser interprets percent signs before Alembic reads either path.
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations").replace("%", "%%"))
    configured_path = DEFAULT_DATABASE_PATH if database_path is None else database_path
    config.set_main_option("sqlalchemy.url", database_url(configured_path.resolve()).replace("%", "%%"))
    return config


@lru_cache(maxsize=1)
def current_migration_heads() -> frozenset[str]:
    """Return the checked-in Alembic heads used by readiness and restore."""
    return frozenset(ScriptDirectory.from_config(_alembic_config()).get_heads())


def required_database_tables() -> frozenset[str]:
    """Return the complete current schema contract without opening user data."""
    return frozenset({"alembic_version", *Base.metadata.tables.keys()})


def _schema_readiness(connection: sqlite3.Connection) -> str:
    tables = {str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if required_database_tables() - tables:
        return "schema_incomplete"
    versions = {str(row[0]) for row in connection.execute("SELECT version_num FROM alembic_version")}
    return "ok" if versions == current_migration_heads() else "migration_pending"


def database_availability(database_path: Path) -> str:
    """Bounded live probe, not an integrity certificate or write admission.

    Bootstrap/restore/deployment still run database_readiness. Routine probes
    read schema metadata only; they never scan the ledger or revision history.
    """
    if not database_path.is_file():
        return "missing"
    try:
        connection = sqlite3.connect(f"{database_path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.25)
        try:
            connection.execute("BEGIN DEFERRED")
            return _schema_readiness(connection)
        finally:
            connection.close()
    except sqlite3.Error:
        return "unavailable"


def roster_history_readiness(connection: sqlite3.Connection) -> str:
    """Validate the same ledger and revision chains on live and snapshot connections."""
    from nicegui_app.persistence.export_profiles import export_profiles_are_valid
    from nicegui_app.persistence.policy_calendars import policy_calendars_are_valid
    from nicegui_app.persistence.custom_templates import custom_templates_are_valid

    if not _fairness_is_reconciled(connection):
        return "fairness_unreconciled"
    if not export_profiles_are_valid(connection):
        return "export_profile_invalid"
    if not policy_calendars_are_valid(connection):
        return "policy_calendar_invalid"
    if not custom_templates_are_valid(connection):
        return "custom_template_invalid"
    return "ok"


def database_readiness(database_path: Path) -> str:
    """Verify SQLite bytes, full table contract, and the current Alembic head read-only."""
    if not database_path.is_file():
        return "missing"
    try:
        connection = sqlite3.connect(
            f"{database_path.resolve().as_uri()}?mode=ro",
            uri=True,
            timeout=SQLITE_BUSY_TIMEOUT_MS / 1_000,
        )
        try:
            connection.execute("BEGIN DEFERRED")
            integrity = connection.execute("PRAGMA quick_check").fetchone()
            if not integrity or integrity[0] != "ok":
                return "failed"
            schema = _schema_readiness(connection)
            if schema != "ok":
                return schema
            from nicegui_app.persistence.backup_policy import backup_policy_is_valid
            if not backup_policy_is_valid(connection):
                return "backup_policy_invalid"
            if not policy_storage_is_valid(connection):
                return "policy_invalid"
            history = roster_history_readiness(connection)
            if history != "ok":
                return history
            from nicegui_app.persistence.dated_drafts import dated_drafts_are_valid
            if not dated_drafts_are_valid(connection):
                return "dated_draft_invalid"
            from nicegui_app.persistence.publications import publications_are_valid
            if not publications_are_valid(connection):
                return "publication_invalid"
            from nicegui_app.persistence.coordination_proofs import coordination_is_valid
            if not coordination_is_valid(connection):
                return "coordination_invalid"
            from nicegui_app.persistence.departure_proofs import departures_are_valid
            if not departures_are_valid(connection):
                return "departure_invalid"
            from nicegui_app.persistence.data_lifecycle import lifecycle_storage_is_valid
            if not lifecycle_storage_is_valid(connection):
                return 'data_lifecycle_invalid'
            from nicegui_app.persistence.availability_collections import collection_records_are_valid
            if not collection_records_are_valid(connection):
                return "availability_collection_invalid"
            from nicegui_app.persistence.member_profile_settings import profile_settings_are_valid
            if not profile_settings_are_valid(connection):
                return "member_profile_settings_invalid"
            from nicegui_app.persistence.notification_state import notification_state_is_valid
            if not notification_state_is_valid(connection):
                return 'notification_state_invalid'
            from nicegui_app.persistence.notification_delivery_exclusions import delivery_exclusions_are_valid
            if not delivery_exclusions_are_valid(connection):
                return 'notification_delivery_policy_invalid'
            from nicegui_app.persistence.teacher_readers import teacher_readers_are_valid
            if not teacher_readers_are_valid(connection):
                return 'teacher_reader_invalid'
            from nicegui_app.persistence.attendance_proofs import attendance_storage_is_valid
            if not attendance_storage_is_valid(connection):
                return 'attendance_invalid'
        finally:
            connection.close()
    except sqlite3.Error:
        return "unavailable"
    return "ok"


def database_url(database_path: Path) -> str:
    return str(URL.create("sqlite", database=str(database_path.resolve())))


def migrate_database(database_path: Path) -> None:
    # The prelaunch baseline is deliberately not an upgrade of rehearsal data.
    # Inspect existing paths read-only before Alembic can alter a single byte.
    if database_path.exists():
        if database_availability(database_path) != "ok":
            raise RuntimeError("This release requires a separate fresh database; retain the old database with its matching release.")
        return
    database_path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(_alembic_config(database_path), "head")
    # Run once at process bootstrap after additive migrations.  Modern SQLite
    # uses this bounded command to refresh only statistics it considers useful;
    # request handlers never execute ANALYZE or PRAGMA optimize.
    connection = sqlite3.connect(database_path, timeout=SQLITE_BUSY_TIMEOUT_MS / 1_000)
    try:
        connection.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        connection.execute("PRAGMA optimize")
    finally:
        connection.close()


def create_sqlite_engine(database_path: Path) -> Engine:
    engine = create_engine(
        database_url(database_path),
        hide_parameters=True,
        connect_args={
            "check_same_thread": False,
            "timeout": SQLITE_BUSY_TIMEOUT_MS / 1_000,
        },
        future=True,
    )

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
        cursor = connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    install_sql_diagnostics(engine)

    return engine


def create_session_factory(database_path: Path) -> sessionmaker[Session]:
    migrate_database(database_path)
    readiness = database_readiness(database_path)
    if readiness != "ok":
        raise RuntimeError(
            "The roster database is not write-ready after migration "
            f"({readiness})."
        )
    # WAL is a persistent database setting rather than a per-connection
    # option. Applying it before the pooled engine opens avoids two concurrent
    # checkouts contending on `PRAGMA journal_mode` during a write.
    connection = sqlite3.connect(database_path, timeout=SQLITE_BUSY_TIMEOUT_MS / 1_000)
    try:
        connection.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        journal_mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()
        if not journal_mode or str(journal_mode[0]).lower() != "wal":
            raise sqlite3.OperationalError("SQLite did not enable WAL journal mode")
    finally:
        connection.close()
    factory = sessionmaker(bind=create_sqlite_engine(database_path), expire_on_commit=False, future=True)
    from nicegui_app.persistence.notification_outbox import enqueue_committed, forget
    event.listen(factory, "before_commit", enqueue_committed)
    event.listen(factory, "after_commit", forget)
    event.listen(factory, "after_rollback", forget)
    return factory
