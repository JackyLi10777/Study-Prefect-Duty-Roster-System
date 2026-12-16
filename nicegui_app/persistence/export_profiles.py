"""Canonical export profile receipts and startup/recovery validation."""

import hashlib
import json
import sqlite3

from nicegui_app.roster_export_profile import (
    BUILT_INS, built_in_profile, decode_profile, encode_profile, profile_id, profile_number,
)

DEFAULT_OPERATION = "export_profile_default_set"
CREATE_OPERATIONS = frozenset({"export_profile_created", "export_profile_duplicated"})
CHANGE_OPERATIONS = frozenset({"export_profile_updated", "export_profile_archived", "export_profile_restored"})
OPERATIONS = CREATE_OPERATIONS | CHANGE_OPERATIONS | {DEFAULT_OPERATION}


def profile_receipt(identity, version, raw, archived, default_id, default_revision):
    return {
        "profileId": identity, "profileVersion": version, "archived": archived,
        "profileDigest": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "defaultId": default_id, "defaultRevision": default_revision,
    }


def export_profiles_are_valid(connection):
    """Read only exact committed and canonical profile versions."""
    try:
        defaults = {0: BUILT_INS[0]}
        profiles = {(identity, 1): (encode_profile(built_in_profile(identity)), False) for identity in BUILT_INS}
        latest = dict.fromkeys(BUILT_INS, 1)
        versions = []
        for identity, version, raw, archived, command, operation, status, receipt_json in connection.execute(
            "SELECT p.profile_id,p.version,p.document,p.archived,p.command_id,c.operation_type,c.status,c.result_json "
            "FROM export_profile_revisions p LEFT JOIN operation_commands c ON c.command_id=p.command_id "
            "ORDER BY p.profile_id,p.version"
        ):
            profile_id(identity)
            profile_number(version)
            settings = decode_profile(raw)
            if (version != latest.get(identity, 0) + 1 or encode_profile(settings) != raw
                    or settings.profile_id != identity or archived not in (0, 1) or status != "committed"
                    or operation not in (CREATE_OPERATIONS if version == 1 else CHANGE_OPERATIONS)
                    or bool(archived) != (operation == "export_profile_archived")
                    or (identity in BUILT_INS and (archived or settings.name != built_in_profile(identity).name))
                    or (operation == "export_profile_restored" and (identity not in BUILT_INS or settings != built_in_profile(identity)))
                    or (version > 1 and profiles[identity, version - 1][1])):
                return False
            profiles[identity, version] = raw, bool(archived)
            latest[identity] = version
            versions.append((identity, version, command, json.loads(receipt_json)))
        seen_commands = set()
        for revision, identity, version, command, operation, status, receipt_json in connection.execute(
            "SELECT d.revision,d.profile_id,d.profile_version,d.command_id,c.operation_type,c.status,c.result_json "
            "FROM export_profile_defaults d LEFT JOIN operation_commands c ON c.command_id=d.command_id ORDER BY d.revision"
        ):
            profile_id(identity)
            profile_number(revision)
            profile_number(version)
            raw, archived = profiles[identity, version]
            receipt = json.loads(receipt_json)
            if (revision != len(defaults) or archived or status != "committed" or operation != DEFAULT_OPERATION
                    or type(receipt["archived"]) is not bool
                    or type(receipt["profileVersion"]) is not int or type(receipt["defaultRevision"]) is not int
                    or receipt != profile_receipt(identity, version, raw, False, identity, revision)):
                return False
            defaults[revision] = identity
            seen_commands.add(command)
        for identity, version, command, receipt in versions:
            default_revision = profile_number(receipt["defaultRevision"], zero=True)
            raw, archived = profiles[identity, version]
            if (command in seen_commands or type(receipt["archived"]) is not bool or type(receipt["profileVersion"]) is not int
                    or receipt != profile_receipt(
                    identity, version, raw, archived, defaults[default_revision], default_revision)):
                return False
            seen_commands.add(command)
        current = defaults[len(defaults) - 1]
        committed = connection.execute(
            "SELECT command_id FROM operation_commands WHERE status='committed' "
            "AND operation_type IN (SELECT value FROM json_each(?))", (json.dumps(sorted(OPERATIONS)),),
        )
        return not profiles[current, latest[current]][1] and seen_commands == {row[0] for row in committed}
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, sqlite3.Error):
        return False
