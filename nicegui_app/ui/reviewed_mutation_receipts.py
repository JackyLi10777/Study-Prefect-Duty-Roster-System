"""Presentation receipt bindings for reviewed administrative commands.

These checks never authorize a command or infer non-commit from missing data.
The existing services retain transaction, actor, policy and recovery ownership.
"""
from hashlib import sha256
from roster_core.command_backup_policy import receipt_backup_valid


def _base(result, attempt, *, notification_recorded=True):
    review, payload = attempt['expected']['review'], attempt['kwargs']
    actor = result.get('actorEvidence') if type(result) is dict else None
    original = review['actorEvidence']
    return (type(result) is dict and result.get('commandId') == payload['command_id']
        and type(result.get('replayed')) is bool and receipt_backup_valid(result)
        and result.get('notificationRecorded') is notification_recorded and type(actor) is dict
        and all(actor.get(key) == original[key] for key in
            ('accountId','personId','identityId','identityVersion','globalGrantVersion')))


def _integer(value, expected):
    return type(value) is int and value == expected


def _digest(value):
    return type(value) is str and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def _publications(rows, versions, command):
    if type(rows) is not list or len(rows) != len(versions):
        return False
    observed = {}
    for row in rows:
        if (type(row) is not dict or set(row) != {'commandId','scheduleId','version','documentDigest'}
                or row['scheduleId'] in observed or type(row['commandId']) is not str
                or row['commandId'] != 'availability-pub:' + sha256((command+'\0'+row['scheduleId']).encode()).hexdigest()[:40]
                or not _digest(row['documentDigest'])
                or not _integer(row['version'], versions.get(row['scheduleId']))):
            return False
        observed[row['scheduleId']] = row['version']
    return observed == versions


def correction_receipt_matches(result, attempt):
    try:
        review, payload = attempt['expected']['review'], attempt['kwargs']
        person_id, action = attempt['args']
        return (_base(result,attempt) and result.get('personId') == person_id == review['personId']
            and result.get('action') == action == review['action']
            and payload['fingerprint'] == review['fingerprint']
            and payload['values'] == review['values']
            and _integer(result.get('version'), payload['expected_version']+1)
            and payload['expected_version'] == review['before']['person']['version']
            and result.get('targetId') == (review['target']['person']['id'] if review['target'] else None)
            and result.get('historicalDocumentsUnchanged') is True
            and all(type(result.get(key)) is list for key in ('publications','drafts','ownership'))
            and (action != 'correct_scheduling_inputs' or result.get('schedulingInputs') == review['schedulingInputs'])
            and (action != 'attribute_manual_fairness' or result.get('manualFairness') == review['manualFairness']))
    except (KeyError,TypeError,ValueError):
        return False


def departure_receipt_matches(result, attempt):
    try:
        review, payload = attempt['expected']['review'], attempt['kwargs']
        identity, = attempt['args']
        previous_case = payload.get('departure_id')
        versions = {row['scheduleId']:row['version']+1 for row in payload.get('adjustments',())}
        waivers = payload.get('waivers',())
        actual_waivers = result.get('waivers')
        return (_base(result,attempt) and identity == review['membershipId'] == result.get('membershipId')
            and result.get('departureId') == (previous_case or payload['command_id'])
            and _integer(result.get('caseVersion'), payload['case_version']+1 if previous_case else 1)
            and _integer(result.get('membershipVersion'), payload['expected_version']+(0 if previous_case else 1))
            and result.get('endsBefore') == payload['ends_before'] == review['endsBefore']
            and result.get('reviewFingerprint') == payload['fingerprint'] == review['fingerprint']
            and result.get('terminationCommitted') is True and result.get('accountsUnchanged') is True
            and result.get('counterpartConsent') is False and _digest(result.get('terminationDigest'))
            and _integer(result.get('unresolvedAssignmentCount'), len(review['affected'])-len(payload.get('adjustments',())))
            and _integer(result.get('unresolvedObligationCount'), len(review['obligations'])-len(waivers))
            and _publications(result.get('publications'),versions,payload['command_id'])
            and type(actual_waivers) is list and len(actual_waivers) == len(waivers)
            and {row['id']:row['version'] for row in actual_waivers} == {row['id']:row['version']+1 for row in waivers}
            and all(_digest(row['effectDigest']) for row in actual_waivers))
    except (KeyError,TypeError,ValueError):
        return False


def deadline_receipt_matches(result, attempt):
    try:
        review, payload = attempt['expected']['review'], attempt['kwargs']
        identity, = attempt['args']
        exception = result['deadlineException']
        return (_base(result,attempt, notification_recorded='scope' not in review)
            and exception.get('scope') == review.get('scope') and result.get('id') == identity == review['id']
            and _integer(result.get('version'), payload['expected_version']+1)
            and payload['expected_version'] == review['version']
            and result.get('role') == 'system_administrator' and result.get('status') == review['status']
            and result.get('proposal') == review['proposal'] and result.get('publications') == []
            and result.get('nextActor') == review['nextActor']
            and exception['reviewFingerprint'] == payload['fingerprint'] == review['fingerprint']
            and exception['reviewedVersion'] == payload['expected_version']
            and exception['until'] == payload['until'] == review['until']
            and all(exception[key] == review[key] for key in ('proposalDigest','previousDeadline',
                'actorEvidence','sourceVersion','sourceDigest','policyRevision','consentUnchanged','headReviewUnchanged'))
            and exception['confirmed'] is True and exception['reason'] == payload['reason'])
    except (KeyError,TypeError,ValueError):
        return False


def retirement_receipt_matches(result, attempt):
    try:
        review, payload = attempt["expected"]["review"], attempt["kwargs"]
        obligation = result.get("obligation")
        return (_base(result, attempt) and result.get("id") == review["id"]
            and result.get("version") == review["version"] + 1 and result.get("status") == "INVALIDATED"
            and result.get("reviewedVersion") == review["version"] and result.get("previousStatus") == review["status"]
            and result.get("scope") == review["scope"] and result.get("proposalDigest") == review["proposalDigest"]
            and result.get("reviewFingerprint") == payload["fingerprint"] == review["fingerprint"]
            and result.get("reason") == payload["reason"] and result.get("dutiesUnchanged") is True
            and result.get("publications") == [] and result.get("counterpartConsent") is False
            and result.get("retiredWaivers") == [
                {"id": item["id"], "version": item["version"] + 1, "status": "INVALIDATED"}
                for item in review["relatedWaivers"]]
            and (obligation is None if review["obligationId"] is None else
                 obligation["id"] == review["obligationId"] and
                 obligation["version"] == review["obligationVersion"] + int(review["releasesReturnRequest"])))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def occupancy_receipt_matches(result, attempt):
    try:
        review, payload = attempt['expected']['review'], attempt['kwargs']
        changes, = attempt['args']
        affected = {row[0] for row in review['inputs']}
        versions = {row[0]:row[1]+1 for row in review['versions'] if row[0] in affected}
        return (_base(result,attempt,notification_recorded=review.get("dutiesChanged", True))
            and list(changes) == review['changes']
            and result.get("externalOverlaps", []) == review.get("externalOverlaps", [])
            and result.get('reviewFingerprint') == payload['fingerprint'] == review['fingerprint']
            and result.get('reason') == payload['reason'] and result.get('conflicts') == review['conflicts']
            and result.get('confirmed') is True and result.get('counterpartConsent') is False
            and _publications(result.get('publications'),versions,payload['command_id'])
            and all(type(result.get(key)) is list for key in ('exceptions','assignmentExceptions'))
            and result.get('scope') == review.get('scope')
            and result.get('procedureWarnings', []) == review.get('procedureWarnings', [])
            and result.get('requestSource') == review.get('requestSource')
            and result.get('invalidatedRequests', []) == [
                dict(requestId=w['requestId'], version=w['version']+1, status='INVALIDATED')
                for w in review.get('procedureWarnings', []) if w['rule'] == 'pending_request']
            and result.get('administrative', False) is payload.get('administrative', False)
            and (bool(result['exceptions'] or result['assignmentExceptions'])
                 or (review.get('administrative') is True and
                     bool(review.get('procedureWarnings') or review.get('requestSource')))))
    except (KeyError,TypeError,ValueError):
        return False
