"""Read-only command/obligation parity; absence alone never means exempt."""
import sqlite3
import json
import re
from roster_core.command_identity import operation_fingerprint
from roster_core.command_backup_policy import policy_version


def validate_backup_frontier(commands, obligations):
    """Return the exact obligations for the frontier's frozen legacy commands."""
    from nicegui_app.persistence.models import BackupObligationRecord

    try:
        legacy = {row['command_id']: row for row in commands if policy_version(row['backup_policy_version']) == 1}
        command_ids = [row['command_id'] for row in commands]
        actual = {row['command_id']: row for row in obligations}
        if len(command_ids) != len(set(command_ids)) or len(actual) != len(obligations) or set(actual) != set(legacy):
            raise ValueError('Missing, duplicate or unexpected security backup obligation.')
        fields = {column.name for column in BackupObligationRecord.__table__.columns}
        for key, row in actual.items():
            if (set(row) != fields or row['operation_type'] != legacy[key]['operation_type']
                    or row['status'] not in ('pending', 'failed', 'completed')
                    or row['status'] == 'completed' and (not row['backup_path'] or row['completed_at'] is None)):
                raise ValueError('Malformed security backup obligation.')
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('Current security backup policy evidence is incomplete; restore remains closed.') from error
    return actual


def _share_history_valid(connection):
    """Legacy shares used a durable transport outbox, never snapshot obligations.

    This narrow historical contract is identified by operation AND matching
    lifecycle evidence, not by a missing obligation. It grants no delivery.
    """
    rows = connection.execute('''SELECT c.command_id,c.status,c.result_json,c.request_fingerprint,
        s.share_id,s.publication_id,s.roster_week_id,s.roster_version,s.content_digest,s.status
        FROM operation_commands c LEFT JOIN external_share_outbox s ON s.command_id=c.command_id
        WHERE c.operation_type='external_share_create' ''').fetchall()
    for cid, status, raw, fingerprint, share, publication, week, version, digest, delivery in rows:
        if (not share or (publication is None) == (week is None) or type(version) is not int or version < 1
                or type(digest) is not str or not re.fullmatch('[0-9a-f]{64}', digest)
                or delivery not in ('pending', 'delivering', 'delivered', 'revocation_pending', 'revoked')):
            return False
        value = json.loads(raw)
        receipt = value.get('receipt') if type(value) is dict else None
        if type(receipt) is not dict or receipt.get('shareId') != share:
            return False
        if value.get('status') in ('pending', 'delivered'):
            if ('expiresAt' not in receipt or fingerprint != operation_fingerprint('external_share_create', {
                    'rosterWeekId': publication or week, 'rosterVersion': version,
                    'contentDigest': digest, 'expiresAt': receipt['expiresAt']})):
                return False
        if status == 'pending':
            if value.get('status') != 'pending' or set(value) != {'status', 'receipt', 'shareKey', 'deliveryPayload'}:
                return False
            if value['deliveryPayload'].get('shareId') != share or delivery not in ('pending', 'delivering', 'revocation_pending', 'revoked'):
                return False
        elif value.get('status') == 'revocation_pending':
            if (set(value) != {'status', 'receipt', 'invalidatedBy'} or not value['invalidatedBy']
                    or receipt.get('rosterWeekId') != (publication or week) or receipt.get('rosterVersion') != version
                    or delivery not in ('revocation_pending', 'revoked')):
                return False
        elif value.get('status') != 'delivered' or set(value) != {'status', 'receipt'} or delivery not in ('delivered', 'revocation_pending', 'revoked'):
            return False
    return True


def backup_policy_is_valid(connection):
    try:
        invalid = connection.execute("""
            SELECT 1 FROM operation_commands c
            LEFT JOIN backup_obligations b ON b.command_id=c.command_id
            WHERE typeof(c.backup_policy_version)<>'integer'
               OR c.backup_policy_version NOT IN (1,2)
               OR c.status NOT IN ('pending','committed')
               OR (c.status='committed' AND (
                    (c.backup_policy_version=1 AND c.operation_type<>'external_share_create' AND (b.command_id IS NULL OR b.operation_type<>c.operation_type
                        OR b.status NOT IN ('pending','failed','completed')
                        OR (b.status='completed' AND (b.backup_path IS NULL OR b.completed_at IS NULL))))
                 OR (c.backup_policy_version=2 AND b.command_id IS NOT NULL)))
               OR (c.operation_type='external_share_create' AND b.command_id IS NOT NULL)
            LIMIT 1
        """).fetchone()
        orphan = connection.execute("""SELECT 1 FROM backup_obligations b
            LEFT JOIN operation_commands c ON c.command_id=b.command_id
            WHERE c.command_id IS NULL OR c.status<>'committed' LIMIT 1""").fetchone()
        return invalid is None and orphan is None and _share_history_valid(connection)
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return False
