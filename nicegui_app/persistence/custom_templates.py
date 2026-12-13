"""Read-only template history checks for startup, backup and restore diagnostics."""
import json
import re
import sqlite3
from roster_core.custom_template import decode_template


def custom_templates_are_valid(connection):
    try:
        versions = {}
        for identity, version, document, active, operation, status, receipt in connection.execute(
            "SELECT t.template_id,t.version,t.document,t.active,c.operation_type,c.status,c.result_json "
            "FROM custom_template_revisions t LEFT JOIN operation_commands c ON c.command_id=t.command_id "
            "ORDER BY t.template_id,t.version"
        ):
            if (re.fullmatch(r"TPL-[0-9a-f]{32}", identity) is None or type(version) is not int
                    or version != versions.get(identity, 0) + 1 or active not in {0, 1}
                    or status != "committed" or operation != ("custom_template_saved" if version == 1 else "custom_template_updated")
                    or json.loads(receipt) != {"identity": identity, "version": version}):
                return False
            decode_template(document)
            versions[identity] = version
        return True
    except (ValueError, TypeError, sqlite3.Error):
        return False
