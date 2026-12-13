"""Deep integrity at backup/restore, not an idle health-probe scan."""
import json
import hashlib
import sqlite3
from roster_core.coordination import SourceState, SourceBatch, apply_batch


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def coordination_is_valid(connection):
    try:
        for namespace, team, revision, adapter, document, command_id in connection.execute(
                "SELECT namespace,team_id,revision,adapter,document,command_id FROM coordination_sources"):
            state = SourceState(namespace, team)
            last = None
            for event_id, source_version, payload, event_command in connection.execute(
                    "SELECT event_id,revision,document,command_id FROM coordination_events WHERE namespace=? ORDER BY revision", (namespace,)):
                batch = SourceBatch.decode(json.loads(payload))
                if (batch.namespace, batch.team_id, batch.event_id, batch.revision) != (namespace, team, event_id, source_version):
                    return False
                updated = apply_batch(state, batch)
                if updated is state:
                    return False
                state, last = updated, event_command
                result = connection.execute("SELECT operation_type,status,result_json FROM operation_commands WHERE command_id=?", (last,)).fetchone()
                receipt = json.loads(result[2]) if result and result[1] == "committed" else {}
                if (not result or result[0] != "phase_b_synthetic_received" or receipt.get("namespace") != namespace
                        or receipt.get("revision") != state.revision or receipt.get("sourceEventId") != event_id
                        or receipt.get("stateDigest") != digest(state.payload()) or receipt.get("confirmed") is not True
                        or receipt.get("adapter") != "synthetic" or not receipt.get("actorEvidence", {}).get("globalGrantVersion")):
                    return False
            if adapter != "synthetic" or revision != state.revision or last != command_id or json.loads(document) != state.payload():
                return False
        return True
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, sqlite3.Error):
        return False
