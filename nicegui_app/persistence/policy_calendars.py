"""Canonical calendar choices and the existing command-receipt binding."""
import hashlib
import json
import sqlite3

from roster_core.effective_policy import decode_policy_calendar, encode_policy_calendar
from roster_core.policy_settings import PolicyRevision
from roster_policy.policy_codec import decode_weekly_policy

CALENDAR_OPERATION = 'policy_calendar_saved'


def calendar_scope(year, revision=None):
    if type(year) is not int or not 1 <= year <= 9998:
        raise ValueError('Choose a valid school year.')
    if revision is not None and (type(revision) is not int or not 0 <= revision < 2**63):
        raise ValueError('Choose the reviewed policy calendar version.')


def calendar_document(calendar):
    return 'null' if calendar is None else encode_policy_calendar(calendar)


def read_calendar_document(raw, year, read_revision):
    calendar = None if raw == 'null' else decode_policy_calendar(raw, read_revision)
    if calendar is not None and calendar.baseline.year_start != year:
        raise ValueError('The policy calendar belongs to another school year.')
    if calendar_document(calendar) != raw:
        raise ValueError('The policy calendar document is not canonical.')
    return calendar


def calendar_receipt(year, revision, raw):
    return {'yearStart': year, 'calendarRevision': revision,
            'calendarDigest': hashlib.sha256(raw.encode('utf8')).hexdigest()}


def policy_calendars_are_valid(connection):
    """Recovery must retain each exact policy and its committed calendar history."""
    try:
        references, latest = {}, {}
        if connection.execute(
            'SELECT 1 FROM operation_commands c LEFT JOIN policy_calendar_revisions p ON p.command_id=c.command_id '
            'WHERE c.operation_type=? AND c.status=? AND p.command_id IS NULL LIMIT 1',
            (CALENDAR_OPERATION, 'committed')).fetchone():
            return False
        def read_policy(year, revision):
            key = year, revision
            if key not in references:
                row = connection.execute('SELECT document FROM school_year_policy_revisions WHERE year_start=? AND revision=?', key).fetchone()
                if row is None:
                    raise ValueError('Missing policy calendar reference.')
                references[key] = PolicyRevision(year, revision, decode_weekly_policy(row[0]))
            return references[key]

        for year, revision, raw, command, operation, status, result in connection.execute(
            'SELECT p.year_start,p.revision,p.document,p.command_id,c.operation_type,c.status,c.result_json '
            'FROM policy_calendar_revisions p LEFT JOIN operation_commands c ON c.command_id=p.command_id '
            'ORDER BY p.year_start,p.revision'):
            calendar_scope(year, revision)
            receipt = json.loads(result)
            if (revision != latest.get(year, 0)+1 or status != 'committed' or operation != CALENDAR_OPERATION
                    or receipt != calendar_receipt(year, revision, raw)
                    or type(receipt['calendarRevision']) is not int or type(receipt['yearStart']) is not int):
                return False
            read_calendar_document(raw, year, read_policy)
            latest[year] = revision
        return True
    except (ValueError, TypeError, KeyError, OverflowError, sqlite3.Error):
        return False
