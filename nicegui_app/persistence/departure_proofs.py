"""Termination provenance checked during recovery, without changing any duties."""
import json
import sqlite3
from .coordination_proofs import digest


def departures_are_valid(connection):
    try:
        for command_id, membership_id, version, document in connection.execute(
                "SELECT command_id,membership_id,version,document FROM membership_departures"):
            original = json.loads(document)
            command = connection.execute("SELECT operation_type,status,result_json FROM operation_commands WHERE command_id=?", (command_id,)).fetchone()
            receipt = json.loads(command[2]) if command and command[1] == "committed" else {}
            if (not command or command[0] not in {"membership_ended", "membership_ended_with_adjustments"}
                    or receipt.get("departureId") != command_id or receipt.get("membershipId") != membership_id
                    or receipt.get("terminationDigest") != digest(original) or original.get("membershipId") != membership_id
                    or original.get("confirmed") is not True or receipt.get("terminationCommitted") is not True
                    or original.get("actorEvidence") != receipt.get("actorEvidence")):
                return False
            count = connection.execute("SELECT COUNT(*) FROM person_corrections WHERE action='membership_departure' AND json_extract(evidence,'$.departureId')=?", (command_id,)).fetchone()[0]
            if count != version:
                return False
        return True
    except (ValueError, TypeError, KeyError, sqlite3.Error):
        return False
