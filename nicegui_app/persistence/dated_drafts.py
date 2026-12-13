"""Read-only integrity checks shared by live readiness and isolated recovery."""
import re
import sqlite3

from roster_core.schedule_draft import decode_draft, draft_kind, encode_draft
from roster_policy.policy_codec import encode_weekly_policy


DATED_DRAFT_TABLES = frozenset({"dated_draft_revisions", "dated_draft_current"})


def dated_drafts_are_valid(connection: sqlite3.Connection) -> bool:
    try:
        history = {}
        metadata = {}
        for identity, version, year, policy_version, monday, document, policy_document, command_type, command_status, mode, weekly_version in connection.execute(
            "SELECT d.schedule_id,d.version,d.year_start,d.policy_revision,d.week_start,d.document,p.document,c.operation_type,c.status,d.mode,d.weekly_policy_revision "
            "FROM dated_draft_revisions d LEFT JOIN school_year_policy_revisions p "
            "ON p.year_start=d.year_start AND p.revision=d.policy_revision "
            "LEFT JOIN operation_commands c ON c.command_id=d.command_id ORDER BY d.schedule_id,d.version"
        ):
            if (type(identity) is not str or re.fullmatch(r"DRAFT-[0-9a-f]{32}", identity) is None
                    or type(version) is not int or not 1 <= version <= 2**63 - 1
                    or version != history.get(identity, 0) + 1 or command_status != "committed"
                    or command_type not in {"dated_draft_created", "dated_draft_regenerated", "dated_draft_policy_adopted", "dated_draft_edited", "dated_draft_rebuilt", "dated_draft_exceptions_revised", "cp_draft_settings_revised", "custom_draft_settings_revised"}):
                return False
            draft = decode_draft(document)
            if (encode_draft(draft) != document or draft.policy_ref.year_start != year
                    or draft.policy_ref.revision != policy_version
                    or draft_kind(draft) != mode
                    or weekly_version != (policy_version if mode == "weekly" else None)
                    or (mode == "weekly" and encode_weekly_policy(draft.policy_ref.policy) != policy_document)
                    or draft.schedule.dates[0].isoformat() != monday):
                return False
            if identity in metadata:
                old_year, old_day, old_mode, old_profile = metadata[identity]
                if (old_year != year or old_mode != mode
                        or old_profile != draft.schedule.mode
                        or (old_day != monday and command_type != {"cp": "cp_draft_settings_revised", "custom": "custom_draft_settings_revised"}.get(mode))):
                    return False
            metadata[identity] = (year, monday, mode, draft.schedule.mode)
            history[identity] = version
        current = {}
        dates = set()
        for identity, version, monday, mode in connection.execute("SELECT schedule_id,version,week_start,mode FROM dated_draft_current"):
            if (identity not in metadata or metadata[identity][1:3] != (monday, mode)
                    or (mode == "weekly" and monday in dates) or type(version) is not int):
                return False
            current[identity] = version
            if mode == "weekly":
                dates.add(monday)
        return current == history
    except (ValueError, TypeError, sqlite3.Error):
        return False
