"""Availability receipt projections; existing services own command identity and commits."""
from nicegui_app.ui.date_display import weekday_selection_text as days_label
from nicegui_app.ui.backup_presentation import backup_label
import hashlib
import json
from uuid import NAMESPACE_URL, UUID, uuid5

from nicegui_app.ui.member_surface import L


def _same(left, right):
    # Stored command replay converts tuple fields to JSON lists.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _request_id(value):
    return type(value) is str and str(UUID(value)) == value


def _publications(result, attempt):
    payload, review = attempt['kwargs'], attempt['expected']['review']
    if payload.get('published_action') != 'COORDINATE':
        return 'publications' not in result and 'authority' not in result
    if result.get('authority') != 'head_availability_coordination' or type(result.get('publications')) is not list:
        return False
    expected = {row['scheduleId']: row['resultVersion'] for row in review['assignments']
        if row['resultVersion'] != row['version']}
    rows = result['publications']
    if len(rows) != len(expected) or len(rows) != review['changedPublications']:
        return False
    seen = set()
    for row in rows:
        identity = row.get('scheduleId')
        digest = row.get('documentDigest')
        if (identity in seen or identity not in expected or type(row.get('version')) is not int
                or row['version'] != expected[identity]
                or row.get('commandId') != 'availability-pub:' + hashlib.sha256(
                    (payload['command_id'] + '\0' + identity).encode()).hexdigest()[:40]
                or type(digest) is not str or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest)):
            return False
        seen.add(identity)
    return True


def availability_receipt_matches(result, attempt):
    """Validate only fields actually supplied by each availability command contract."""
    try:
        from roster_core.command_backup_policy import receipt_backup_valid
        payload, expected = attempt['kwargs'], attempt['expected']
        if not (type(result) is dict and result.get('commandId') == payload['command_id']
                and receipt_backup_valid(result)
                and type(result.get('replayed')) is bool and type(result.get('version')) is int
                and result['version'] >= 1):
            return False
        kind = expected['kind']
        if kind == 'release':
            return (result.get('requestId') == attempt['args'][0]
                and result.get('requestVersion') == payload['expected_version']
                and result.get('status') == 'restriction_released'
                and result.get('baselineUnchanged') is True and _same(result.get('scope'), expected['scope'])
                and expected['scope']['start'] <= result['effectiveFrom'] <= expected['scope']['end'])
        if kind == 'withdrawal':
            return (result.get('requestId') == attempt['args'][0]
                and type(result.get('requestVersion')) is int
                and result['requestVersion'] == payload['expected_version'] + 1
                and result.get('status') == 'withdrawn')
        review = expected['review']
        if kind == 'decision':
            return (result.get('requestId') == attempt['args'][0]
                and type(result.get('requestVersion')) is int
                and result['requestVersion'] == payload['expected_version'] + 1
                and result['version'] == review['personVersion'] + int(payload['approve'])
                and result.get('status') == ('approved' if payload['approve'] else 'rejected')
                and _same(result.get('effectiveDays'), review['after'] if payload['approve'] else review['current'])
                and result.get('publishedAction') == payload['published_action'] and _publications(result, attempt))
        added, removals = review['added'], review['removals']
        if result['version'] != payload['expected_version'] + int(bool(added or removals)):
            return False
        if kind == 'recurring':
            return (result.get('status') == ('pending_head' if removals else 'saved' if added else 'unchanged')
                and _same(result.get('effectiveDays'), review['effective_while_pending'])
                and _same(result.get('added'), added) and _same(result.get('pendingRemovals'), removals)
                and (_request_id(result.get('requestId')) if removals else result.get('requestId') is None))
        return (kind == 'maintenance' and result.get('personId') == attempt['args'][0]
            and result.get('status') == ('saved' if added or removals else 'unchanged')
            and result.get('basis') in ('head_direct_maintenance', 'head_maintenance')
            and _same(result.get('effectiveDays'), attempt['args'][1])
            and result.get('publishedAction') == payload['published_action']
            and result.get('reason') == payload['reason'].strip()
            and _same(result.get('review'), review)
            and result.get('requestId') == (str(uuid5(NAMESPACE_URL,
                'service-weave:head-maintenance:' + payload['command_id'])) if removals else None)
            and _publications(result, attempt))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def availability_receipt_text(result):
    labels = {'restriction_released': L('已解除這項限制', 'Restriction lifted'),
        'saved': L('可當值日已儲存', 'Availability saved'), 'unchanged': L('可當值日沒有變更', 'Availability unchanged'),
        'pending_head': L('已提交更改可當值日的申請，等候 Head 批准', 'Additions saved; reductions await Head approval'),
        'approved': L('已批准更改可當值日', 'Reduction approved'), 'rejected': L('申請未獲批准，新增的可當值日維持不變', 'Declined; additions retained'),
        'withdrawn': L('已撤回申請，新增的可當值日維持不變', 'Request withdrawn; additions retained')}
    text = labels[result['status']] + f" · v{result.get('requestVersion', result['version'])}"
    if 'publications' in result:
        text += L(f"；已同步調整 {len(result['publications'])} 份週表", f"; updated {len(result['publications'])} rosters")
    if result['status'] == 'withdrawn' and result.get('backupStatus') == 'verified':
        text += L('；備份已核實。', '; Backup verified.')
    return text


def availability_receipt_summary(result):
    """Concise presentation only; approved/pending semantics remain visible."""
    labels = {
        'restriction_released': L('已解除這項限制。其他限制及已發布的當值不變。',
            'Restriction lifted. Other restrictions and published duties remain unchanged.'),
        'saved': L('可當值日已儲存。', 'Availability saved.'),
        'unchanged': L('可當值日沒有變更。', 'Availability unchanged.'),
        'pending_head': L('申請已提交，等候 Head 批准。',
            'Changes saved. Requested reductions await Head approval.'),
        'approved': L('已批准更改可當值日的申請。', 'Reduction request approved.'),
        'rejected': L('申請未獲批准，原有的可當值日維持不變。',
            'Reduction request declined. Availability already in effect is unchanged.'),
        'withdrawn': L('申請已撤回；已生效的可當值日不變。',
            'Request withdrawn. Availability already in effect is unchanged.'),
    }
    text = labels[result['status']]
    if result['status'] == 'pending_head' and result.get('pendingRemovals'):
        days = days_label(result['pendingRemovals'])
        text = L(f'已申請將{days}改為不可當值，等候 Head 批准。', f'Requested reductions await Head approval: {days}.')
        if result.get('added'):
            new_days = days_label(result['added'])
            text = L(f'已新增{new_days}為可當值日。', f'{new_days} now available. ') + text
    if 'publications' in result:
        text += L(f" 已同步調整 {len(result['publications'])} 份週表。",
            f" Updated {len(result['publications'])} rosters.")
    return text


def availability_receipt_details(result):
    """Human-readable outcome details; internal references stay in the receipt."""
    rows = [
        L('可當值日版本：', 'Availability version: ') + str(result['version']),
    ]
    if 'requestVersion' in result:
        rows.append(L('申請版本：', 'Request version: ') + str(result['requestVersion']))
    rows.append(L('備份狀態：', 'Backup status: ') + (
        backup_label(result, L('已核實', 'Verified'), L('待處理', 'Pending'))))
    if result.get('publications'):
        rows.append(L('已更新更表版本：', 'Updated roster versions: ') + ', '.join(
            'v' + str(publication['version']) for publication in result['publications']))
    return '\n'.join(rows)
