"""Read-only template history checks for startup, backup and restore diagnostics."""
import json
import re
import sqlite3
from roster_core.custom_template import decode_template


def custom_templates_are_valid(connection):
    try:
        if connection.execute(
            "SELECT 1 FROM operation_commands c LEFT JOIN custom_template_revisions t ON t.command_id=c.command_id "
            "WHERE c.operation_type IN ('custom_template_saved','custom_template_updated') "
            "AND c.status='committed' AND t.command_id IS NULL LIMIT 1"
        ).fetchone():
            return False
        versions = {}
        for identity, version, document, active, operation, status, receipt in connection.execute(
            "SELECT t.template_id,t.version,t.document,t.active,c.operation_type,c.status,c.result_json "
            "FROM custom_template_revisions t LEFT JOIN operation_commands c ON c.command_id=t.command_id "
            "ORDER BY t.template_id,t.version"
        ):
            result = json.loads(receipt)
            if (re.fullmatch(r"TPL-[0-9a-f]{32}", identity) is None or type(version) is not int
                    or version != versions.get(identity, 0) + 1 or active not in {0, 1}
                    or status != "committed" or operation != ("custom_template_saved" if version == 1 else "custom_template_updated")
                    or result != {"identity": identity, "version": version} or type(result["version"]) is not int):
                return False
            decode_template(document)
            versions[identity] = version
        return True
    except (ValueError, TypeError, sqlite3.Error):
        return False
