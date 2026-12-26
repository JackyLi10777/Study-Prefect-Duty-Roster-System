"""Read-only publication/history/index integrity for readiness and recovery."""
import sqlite3

from roster_core.schedule_draft import decode_draft
from roster_core.publication import RebuildSource, decode_publication, effective_occupancy, encode_publication, validate_transition
from .member_retention import BATCH_ORDER, BATCH_QUERY, PROOF_QUERY, batch_proofs, proofs_from_rows, validate_retention_proofs
from . import member_weekday_consent
from . import draft_return_proofs
from . import occupancy_proofs

PUBLICATION_TABLES = frozenset({"publication_series", "publication_revisions", "publication_current", "publication_occupancy", "publication_rebuilds", "publication_notice_events"})


def occupancy_values(item):
    return (item.person_id, item.duty_date.isoformat(), item.mode.value, item.schedule_id.value,
            item.version, item.seat.business.value, item.seat.seat_index, item.team_id, item.start_minute, item.end_minute)


def publications_are_valid(connection: sqlite3.Connection) -> bool:
    try:
        from .deadline_exceptions import validate_history
        validate_history(connection)
        series = dict(connection.execute("SELECT schedule_id,source_draft_id FROM publication_series"))
        history = {}
        revisions = {}
        retention_proofs = None
        weekday_proofs = None
        draft_proofs = None
        for identity, version, source_id, source_version, document, command_id, created_at, source_document, command_type, command_status in connection.execute(
            "SELECT r.schedule_id,r.version,r.source_draft_id,r.source_draft_version,r.document,r.command_id,r.created_at,"
            "d.document,c.operation_type,c.status FROM publication_revisions r "
            "LEFT JOIN dated_draft_revisions d ON d.schedule_id=r.source_draft_id AND d.version=r.source_draft_version "
            "LEFT JOIN operation_commands c ON c.command_id=r.command_id ORDER BY r.schedule_id,r.version"
        ):
            value = decode_publication(document)
            if (value.identity.value != identity or type(version) is not int or value.version != version
                    or value.source.identity != source_id or value.source.version != source_version
                    or series.get(identity) != source_id or value.command_id != command_id or not created_at
                    or command_status != "committed" or command_type != "publication_" + value.operation
                    or encode_publication(value) != document):
                return False
            validate_transition(history.get(identity), value, decode_draft(source_document))
            occupancy_proofs.validate_proofs((value,), connection.execute)
            if value.draft_returns:
                if draft_proofs is None:
                    draft_proofs = (connection.execute(draft_return_proofs.DRAFT_QUERY+" WHERE r.draft_id IS NOT NULL").fetchall(),
                                    connection.execute(member_weekday_consent.PROOF_QUERY).fetchall())
                draft_return_proofs.validate_draft_return_proofs((value,), *draft_proofs)
            if getattr(value.plan, "retained_weekdays", ()):
                if retention_proofs is None:
                    retention_proofs = proofs_from_rows(connection.execute(PROOF_QUERY + " WHERE r.status='approved'"))
                    retention_proofs.update(batch_proofs(connection.execute(BATCH_QUERY + BATCH_ORDER)))
                validate_retention_proofs((value,), retention_proofs)
            if getattr(value.plan, "weekday_consents", ()):
                if weekday_proofs is None:
                    weekday_proofs = member_weekday_consent.proofs_from_rows(connection.execute(member_weekday_consent.PROOF_QUERY))
                member_weekday_consent.validate_consent_proofs((value,), weekday_proofs)
            if value.restored_from is not None:
                prior = revisions.get((identity, value.restored_from[0]))
                if prior is None or prior.status != "published":
                    return False
                key = value.restored_from[1]
                old = next((cell for cell in prior.plan.cells if cell.key == key), None)
                new = next((cell for cell in value.plan.cells if cell.key == key), None)
                if old is None or new is None or old.state != "assigned" or new.prefect_id != old.prefect_id:
                    return False
            history[identity] = value
            revisions[(identity, version)] = value
        if set(series) != set(history):
            return False
        proofs = {}
        last_draft = {}
        for identity, withdrawn_version, draft_id, first_version, command_id, draft_command, command_type, command_status in connection.execute(
            "SELECT b.schedule_id,b.withdrawn_version,b.draft_id,b.first_draft_version,b.command_id,d.command_id,c.operation_type,c.status "
            "FROM publication_rebuilds b LEFT JOIN dated_draft_revisions d ON d.schedule_id=b.draft_id AND d.version=b.first_draft_version "
            "LEFT JOIN operation_commands c ON c.command_id=b.command_id ORDER BY b.schedule_id,b.withdrawn_version"
        ):
            proof = RebuildSource(withdrawn_version, first_version, command_id)
            withdrawn = revisions.get((identity, withdrawn_version))
            if (withdrawn is None or withdrawn.status != "withdrawn" or draft_id != withdrawn.source.identity
                    or first_version <= max(withdrawn.source.version, last_draft.get(identity, 0))
                    or draft_command != command_id or command_type != "dated_draft_rebuilt" or command_status != "committed"):
                return False
            proofs[identity, withdrawn_version] = proof
            last_draft[identity] = first_version
        for value in revisions.values():
            if value.rebuilt_from is not None and proofs.get((value.identity.value, value.rebuilt_from.withdrawn_version)) != value.rebuilt_from:
                return False
        current = dict(connection.execute("SELECT schedule_id,version FROM publication_current"))
        if current != {identity: value.version for identity, value in history.items()}:
            return False
        expected = {occupancy_values(item) for item in effective_occupancy(tuple(history.values()))}
        actual = set(connection.execute("SELECT person_id,duty_date,mode,schedule_id,version,business,seat_index,team_id,start_minute,end_minute FROM publication_occupancy"))
        if actual != expected:
            return False
        from .publication_notices import validate_history
        validate_history(connection.execute)
        return True
    except (ValueError, TypeError, AttributeError, KeyError, sqlite3.Error):
        return False
