"""Shared presentation navigation for authenticated role pages.

Live service grants select ordinary links. The explicit synthetic trial keeps
its own role selector; page/service guards remain the operation authority.
"""
import asyncio
import hashlib
import inspect
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit
from nicegui import app, ui
from nicegui_app.ui.brand import render_service_weave_mark
from nicegui_app.ui.i18n import MESSAGES, current_locale, t, ZH_HK
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.trial_navigation_icons import navigation_icon
from nicegui_app.ui.member_surface import has_study_work_access


def _word(zh, en):
    return zh if current_locale() == ZH_HK else en


def register_page_leave_guard(guard):
    """Let the current task own its editable-input and recovery boundary."""
    ui.context.client._sy_page_leave_guard = guard


def _connected(client):
    return not client.is_deleted and client.has_socket_connection


def _navigation_identity_active(client):
    if not _connected(client):
        return False
    from nicegui_app.runtime import current_page_context, require_runtime_principal_active
    try:
        require_runtime_principal_active(current_page_context().principal)
        original = getattr(client, '_sy_navigation_role_key', None)
        if original is not None:
            current = navigation_context()
            return current is not None and (current['role'], current['key']) == original
        return True
    except PermissionError:
        return False


async def confirm_page_discard(warning):
    """Wait for the ordinary NiceGUI submit/dismiss event, independent of RPC timeouts."""
    from nicegui_app.ui.components import action, dialog
    from nicegui_app.ui.page_shared import _delete_dialog_after_close

    client = ui.context.client
    if not _connected(client) or getattr(client, '_sy_leave_dialog', None) is not None:
        return False
    if not getattr(client, '_sy_leave_disconnect_hook', False):
        def cancel_pending():
            active = getattr(client, '_sy_leave_dialog', None)
            if active is not None and not active.is_deleted:
                active.submit(False)
        client.on_disconnect(cancel_pending)
        client._sy_leave_disconnect_hook = True

    with dialog(title=_word('確認離開', 'Confirm leaving'), description=warning,
                presentation='alert', test_id='page-leave-confirm') as modal:
        with ui.row().classes('w-full justify-end flex-wrap'):
            action(_word('留下繼續編輯', 'Stay and edit'), variant='secondary',
                   on_click=lambda: modal.submit(False), test_id='page-leave-stay').props('autofocus')
            action(_word('放棄並繼續', 'Discard and continue'),
                   on_click=lambda: modal.submit(True), test_id='page-leave-discard')
    _delete_dialog_after_close(modal)
    client._sy_leave_dialog = modal
    try:
        accepted = await modal
    finally:
        client._sy_leave_dialog = None
        if not _connected(client) and not modal.is_deleted:
            modal.delete()
        elif not modal.is_deleted and modal.value:
            modal.close()
    return accepted is True and _navigation_identity_active(client) and not _navigation_locked(client)


async def confirm_native_page_leave(warning=None, *, browser_handles_draft=True):
    client = ui.context.client
    if not _connected(client):
        return False
    # Bound both the browser response and the edge where the socket disconnects
    # while NiceGUI is waiting to send this read-only probe.
    try:
        reply = await asyncio.wait_for(client.run_javascript('''(() => {
      const draftDirty = window.__syDraftDirty === true;
      return {
        composing: document.body.dataset.syFormComposing === 'true'
          || !!document.querySelector('[data-setting-composing="true"]'),
        dirty: document.body.dataset.syFormDirty === 'true' || draftDirty,
        draftBeforeUnload: draftDirty && typeof window.__syDraftBeforeUnloadCleanup === 'function',
      };
    })()'''), timeout=1.0)
    except TimeoutError:
        if _connected(client):
            ui.notify(_word('未能核對目前畫面；原頁及輸入保留。',
                            'The page could not be checked; it and its inputs are retained.'), type='warning')
        return False
    if not _connected(client) or type(reply) is not dict or reply.get('composing') is not False:
        return False
    if reply.get('dirty') is False or (browser_handles_draft and reply.get('draftBeforeUnload') is True):
        return _navigation_identity_active(client) and not _navigation_locked(client)
    return reply.get('dirty') is True and await confirm_page_discard(warning or _word(
        '此頁有尚未儲存的內容。放棄並離開？',
        'This page has unsaved changes. Discard them and leave?'))


_NAVIGATION_CONTROLS = re.compile(r'[\x00-\x1f\x7f-\x9f]')
_INVALID_PERCENT_ESCAPE = re.compile(r'%(?![A-Fa-f0-9]{2})')


def _navigation_destination(value, *, operator=False, trial=False):
    if (type(value) is not str or len(value) > 2048 or not value.startswith('/')
            or value.startswith('//') or '\\' in value or _NAVIGATION_CONTROLS.search(value)
            or _INVALID_PERCENT_ESCAPE.search(value)):
        return None
    try:
        if _NAVIGATION_CONTROLS.search(unquote(value, errors='strict')):
            return None
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        return None
    path = parsed.path
    if path == '/auth/member/help' or trial and path in {'/local', '/local/maintenance'}:
        return path if not parsed.query and not parsed.fragment else None
    member = re.fullmatch(r'/members(?:/[A-Za-z0-9_-]+)*/?', path)
    operator_path = operator and (path in _operator_navigation()[0]
                                  or re.fullmatch(r'/rosters/[A-Za-z0-9_-]+(?:/adjustments)?/?', path))
    if not member and not operator_path:
        return None

    query = parse_qs(parsed.query, keep_blank_values=True)
    allowed = {'page', 'view', 'filter', 'year', 'week', 'publication', 'identity', 'request_id', 'stage', 'draft', 'task'}
    if path == '/members/help' and query == {'reader': ['true']}:
        allowed.add('reader')
    if path == '/members/notifications':
        order, focus, position = query.get('order', ['latest']), query.get('focus', []), query.get('position', [])
        if (len(order) != 1 or order[0] not in {'latest', 'deadline'}
                or order[0] == 'deadline' and query.get('view') != ['needs_action']
                or focus and (len(focus) != 1 or not re.fullmatch(r'[a-f0-9]{24}-(?:action|detail)', focus[0]))
                or position and (len(position) != 1 or not re.fullmatch(r'(?:[0-9]|1[0-9])', position[0])
                                 or query.get('view') != ['needs_action'] or len(focus) != 1)):
            return None
        allowed.update(('order', 'focus', 'position'))
    if 'inbox' in query:
        from nicegui_app.ui.inbox_navigation import inbox_task_allowed
        if not inbox_task_allowed(path) or len(query['inbox']) != 1 or len(query['inbox'][0]) > 80:
            return None
        allowed.add('inbox')
    if path in {'/members/exchanges/new', '/members/reciprocal/new', '/members/cover/new'}:
        allowed.update(('date', 'post', 'index', 'version'))
    if operator_path or re.match(r'^/members/head/rosters(?:/|$)', path):
        allowed.update(('mode', 'cp_edit', 'cp_version', 'custom_edit', 'custom_version', 'custom_copy', 'policy_year', 'from_task'))
    if query.keys() - allowed:
        return None
    return urlunsplit(('', '', parsed.path, parsed.query, parsed.fragment))


def _scoped_navigation_destination(value):
    context = navigation_context()
    if context is not None:
        return _navigation_destination(value, operator=context['role'] == 'operator', trial=context['trial'])
    # Keep the existing maintenance and Guest workbench catalog, when the
    # role-specific navigation shell is not installed.
    from nicegui_app.runtime import current_page_context
    from nicegui_app.ui.page_catalog import WORKBENCH_ACCESS_MODES
    try:
        operator = current_page_context().principal.mode in WORKBENCH_ACCESS_MODES
    except PermissionError:
        return None
    return _navigation_destination(value, operator=operator)


def _navigation_unavailable():
    return _word('未能開啟此頁。原頁及輸入保留，請從導覽重新選擇。',
                 'Could not open this page. This page and its inputs are retained. Select the destination again.')


def _navigation_locked(client):
    for owner in tuple(getattr(client, '_sy_navigation_owners', ())):
        if owner.navigation_locked():
            owner.note(_word('請先核對目前操作及待處理的復原結果，再離開此頁。',
                            'Reconcile the current operation and pending recovery before leaving.'))
            return True
    return False


def guarded_navigation_link(link):
    """Keep a real href, while ordinary same-tab clicks obey the task owner."""
    link.props('data-sy-guarded-navigation tabindex=0')

    async def follow(event):
        args = event.args if isinstance(event.args, dict) else {}
        destination = _scoped_navigation_destination(args.get('href'))
        if destination is None:
            ui.notify(_navigation_unavailable(), type='warning')
            return
        await navigate_with_page_guard(destination)

    link.on('click', follow, js_handler='''event => {
      if(event.button!==0||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
      event.preventDefault();
      const href=event.currentTarget.getAttribute('href');
      if(href===location.pathname+location.search+location.hash &&
         !event.currentTarget.hasAttribute('data-sy-reload-current'))return;
      emit({href});
    }''')
    return link


async def navigate_with_page_guard(destination, *, inbox_next=False):
    """Navigate a server-owned task destination under the current page owner.

    Browser-supplied hrefs are scoped by guarded_navigation_link. Task buttons
    also pass through the same local route validation before dispatch.
    """
    client = ui.context.client
    if getattr(client, '_sy_navigation_busy', False) or not _connected(client):
        return
    client._sy_navigation_busy = True
    try:
        if _navigation_locked(client):
            return
        destination = _navigation_destination(destination) or _scoped_navigation_destination(destination)
        if destination is None:
            ui.notify(_navigation_unavailable(), type='warning')
            return
        guard = getattr(client, '_sy_page_leave_guard', confirm_native_page_leave)
        allowed = guard()
        if inspect.isawaitable(allowed):
            allowed = await allowed
        if (allowed is not True or guard is not getattr(client, '_sy_page_leave_guard', confirm_native_page_leave)
                or not _navigation_identity_active(client) or _navigation_locked(client)):
            return
        if destination == '/local/maintenance':
            from nicegui_app.runtime import current_page_context
            from nicegui_app.access_context import session_view_scope
            context = navigation_context()
            if not context or not context.get('maintenance'):
                return
            view = session_view_scope(current_page_context().principal)
            # Browsers send Origin: null on a form POST under our no-referrer policy.
            # Keep strict same-origin validation. Share only the local origin on this request.
            message = _word('未能切換工作區，請重新載入。', 'Could not switch workspace. Reload the page.')
            ui.run_javascript("""(async (view, message) => {
              const control = document.querySelector('[data-testid="trial-maintenance"]');
              if (!control || control.disabled) return;
              control.disabled = true;
              try {
                const response = await fetch('/local/maintenance', {
                  method: 'POST', mode: 'same-origin', credentials: 'same-origin',
                  referrerPolicy: 'origin', redirect: 'error', body: new URLSearchParams({view})
                });
                if (response.ok) {
                  const {destination} = await response.json();
                  if (destination === '/' || destination === '/members/head') {
                    window.location.replace(destination);
                    return;
                  }
                }
              } catch {}
              control.disabled = false;
              window.Quasar?.Notify?.create({message, type:'warning'});
            })("""+json.dumps(view)+","+json.dumps(message)+")")
            return
        # A draft's browser-owned beforeunload may wait for the user. Navigation
        # dispatch does not await a JS result after that prompt.
        ui.run_javascript('''(() => {
          const destination='''+json.dumps(destination)+''';
          const inboxNext='''+json.dumps(inbox_next)+''';
          if(window.__syNavigateApproved)window.__syNavigateApproved(destination, inboxNext);
          else if(!inboxNext) {
            window.addEventListener('pagehide',()=>sessionStorage.setItem('sy:route-focus','main'),{once:true});
            window.location.assign(destination);
          }
        })()''')
    except TimeoutError as error:
        from nicegui_app.observability import record_operator_failure
        reference = record_operator_failure(error, action="page_leave_check")
        if _connected(client):
            ui.notify(_word('未能核對目前畫面；原頁及輸入保留。參考編號：',
                            'The page could not be checked; it and its inputs are retained. Reference: ') + reference, type='warning')
    finally:
        client._sy_navigation_busy = False


def _routes(locale=None):
    word = _word if locale is None else lambda zh, en: zh if locale == ZH_HK else en

    def message(key):
        labels = MESSAGES[key]
        return word(labels[ZH_HK], labels['en'])

    return {
        '/members': word('我的當值', 'My duties'),
        '/members/head': word('Head 工作台', 'Head workbench'),
        '/members/head?task=published': word('已發布更表', 'Published rosters'),
        '/members/head?task=settings': word('隊伍聯絡與協作設定', 'Team contact and collaboration settings'),
        '/members/head/rosters': word('更表', 'Duty rosters'),
        '/members/head/rosters/history': word('草稿與歷史', 'Drafts and history'),
        '/members/head/reports': word('業務報表', 'Operational reports'),
        '/members/notifications': word('我的通知', 'My notifications'),
        '/members/exchanges': message('member_exchange_requests_and_replies'),
        '/members/reciprocal': message('member_return_duty_progress'),
        '/members/exchanges/new': message('member_request_swap'),
        '/members/reciprocal/new': message('member_request_cover_with_return'),
        '/members/cover/new': message('member_request_cover_without_return'),
        '/members/availability': word('我的可當值日', 'My availability'),
        '/members/availability-collections': message('member_annual_availability_questionnaire'),
        '/members/head/exchanges': word('調更審批', 'Exchange reviews'),
        '/members/head/availability': word('可當值日管理', 'Availability management'),
        '/members/head/availability/manage': word('人員可當值日', "People's availability"),
        '/members/head/availability-collections': word('風紀名單與問卷', 'Prefect list and questionnaire'),
        '/members/head/memberships': word('學年隊籍', 'School-year memberships'),
        '/members/head/departures': word('離隊安排', 'Departure arrangements'),
        '/members/head/reciprocal': word('管理補當值安排', 'Return-cover management'),
        '/members/rosters': word('已發布更表', 'Published rosters'),
        '/members/security': word('個人設定', 'Personal settings'),
        '/members/security/manage': word('系統管理', 'System administration'),
        '/members/security/manage?task=study': word('隊伍工作範圍', 'Team work scope'),
        '/members/security/manage?task=accounts': word('帳戶登入及權限', 'Account sign-in and permissions'),
        '/members/security/manage?task=teacher-access': word('老師閱表授權', 'Teacher roster access'),
        '/members/security/identities': word('身份核對', 'Identity review'),
        '/members/security/transfers': word('登入轉移', 'Login transfer'),
        '/members/security/data-lifecycle': word('資料保留與處置', 'Data lifecycle'),
        '/members/security/attendance': word('出席例外管理', 'Attendance administration'),
        '/members/security/coordination': word('跨隊伍資料核對', 'Cross-team review'),
        '/members/security/delivery': word('通知傳送紀錄', 'Notification delivery records'),
        '/members/security/deadlines': word('提案期限例外', 'Deadline exceptions'),
        '/members/security/obligations': word('補當值豁免審核', 'Obligation exceptions'),
        '/members/security/occupancy': word('當值衝突例外', 'Occupancy exceptions'),
        '/members/head/policy-migration': word('政策更新核對', 'Policy migration review'),
        '/members/attendance': word('出席紀錄', 'Attendance records'),
        '/members/help': word('使用說明', 'Help'),
        '/members/help#contacts': word('聯絡方式', 'Contacts'),
        '/members/help#published-rosters': word('閱表說明', 'Reader guide'),
        '/members/help#system-admin': word('管理操作說明', 'Administration guide'),
        '/members/devotional': word('經文與默想', 'Scripture and reflection'),
        '/members/support': word('報告問題', 'Report a problem'),
    }


def navigation_context(*, personal=False):
    """Resolve presentation from the verified session, never a URL role label."""
    if getattr(app.state, 'service_weave_owner_trial', None):
        state = getattr(ui.context.client.request, 'state', None)
        role = getattr(state, 'service_weave_trial_role', None)
        key = getattr(state, 'service_weave_trial_navigation_key', '')
        if role not in {'head', 'member', 'member_counterpart', 'teacher', 'operator'} or len(key) != 64:
            return None
        if role == 'operator':
            from nicegui_app.access_context import AccessMode
            from nicegui_app.runtime import current_page_context
            # The provider's presentation role must agree with the independently
            # verified principal. A role label never becomes ADMIN authority.
            if current_page_context().principal.mode is not AccessMode.ADMIN:
                return None
            return {'role': role, 'key': key, 'trial': True,
                'maintenance': bool(getattr(state, 'service_weave_trial_maintenance', False)),
                'teamHead': False, 'systemAdministrator': False}
        from nicegui_app.access_context import AccessMode
        from nicegui_app.runtime import current_page_context, get_member_portal
        try:
            if current_page_context().principal.mode is not AccessMode.MEMBER:
                return None
            # Synthetic role selection is presentation, not a durable grant.
            # Read the same current authority used by ordinary role pages.
            grants = get_member_portal().help_context(include_preference_scope=True) if personal else get_member_portal().help_context()
        except PermissionError:
            return None
        maintenance = role == 'head' and grants['teamHead'] and bool(
            getattr(state, 'service_weave_trial_maintenance', False))
        role = ('head' if grants['teamHead'] else 'teacher' if grants.get('readerOnly') else
            'member_counterpart' if role == 'member_counterpart' else 'member')
        scope_key = ([grants['studyWorkYear']] if grants.get('studyWorkYear') is not None else []) + (['member'] if grants.get('alsoMember') else [])
        correlation = json.dumps([key, role, grants['teamHead'], grants['systemAdministrator'], *scope_key],
            separators=(',', ':'))
        return {**grants, 'role': role, 'key': hashlib.sha256(correlation.encode('utf8')).hexdigest(),
            'trial': True, 'maintenance': maintenance}
    from nicegui_app.access_context import AccessMode
    from nicegui_app.runtime import current_page_context, get_member_portal
    try:
        principal = current_page_context().principal
        if principal.mode is not AccessMode.MEMBER:
            return None
        # Existing read-only service verifies the current account, membership,
        # reader activation and global grant. No administrative adapter escapes.
        grants = get_member_portal().help_context(include_preference_scope=True) if personal else get_member_portal().help_context()
    except PermissionError:
        # The route keeps its existing sign-in/denial presentation.
        return None
    role = 'head' if grants['teamHead'] else 'teacher' if grants.get('readerOnly') else 'member'
    scope_key = ([grants['studyWorkYear']] if grants.get('studyWorkYear') is not None else []) + (['member'] if grants.get('alsoMember') else [])
    correlation = json.dumps([principal.session_id, principal.auth_epoch, role,
        grants['teamHead'], grants['systemAdministrator'], *scope_key], separators=(',', ':'))
    return {**grants, 'role': role, 'trial': False,
        'key': hashlib.sha256(correlation.encode('utf8')).hexdigest()}


def _operator_navigation():
    """Project the original allowed catalog, preserving all existing groups."""
    from nicegui_app.access_context import AccessMode
    from nicegui_app.ui.page_catalog import (
        mobile_navigation_for, navigation_groups_for, portal_pages_for,
    )
    groups = list(navigation_groups_for(AccessMode.ADMIN))
    portals = portal_pages_for(AccessMode.ADMIN)
    if portals:
        groups.append(('nav_about_maintenance', portals))
    pages = {page.route: page for _, members in groups for page in members}
    quick = tuple(page.route for page in mobile_navigation_for(AccessMode.ADMIN))
    secondary = tuple((t(key), tuple(page.route for page in members if page.route not in quick))
        for key, members in groups if any(page.route not in quick for page in members))
    return ({path: t(page.title_key) for path, page in pages.items()},
        {path: page.icon for path, page in pages.items()}, quick, secondary)


def _secondary_navigation(context):
    """Expose existing tools only for their current independent grants."""
    groups = []
    if has_study_work_access(context):
        groups.append((_word('更表與審核', 'Rosters and reviews'), (
            '/members/head?task=published', '/members/head/exchanges',
            '/members/head/availability', '/members/head/reciprocal')))
        groups.append((_word('隊伍管理', 'Team management'), (
            '/members/head/memberships', '/members/head/departures',
            '/members/head/availability-collections', '/members/head?task=settings')))
    if context['role'] in {'member', 'member_counterpart'}:
        groups.append((_word('補當值與問卷', 'Return duties and forms'), (
            '/members/reciprocal', '/members/availability-collections')))
    elif context['teamHead'] or context.get('alsoMember'):
        groups.append((_word('我的申請與登記', 'My requests and availability'), (
            '/members/exchanges', '/members/reciprocal', '/members/availability',
            '/members/availability-collections')))
    if context['teamHead'] and context['systemAdministrator']:
        groups.append((_word('帳戶與權限', 'Accounts and access'), (
            '/members/security/manage?task=accounts', '/members/security/manage?task=teacher-access',
            '/members/security/identities', '/members/security/transfers',
            '/members/security/manage?task=study')))
        groups.append((_word('當值例外', 'Duty exceptions'), (
            '/members/security/attendance', '/members/security/deadlines',
            '/members/security/obligations', '/members/security/occupancy')))
        groups.append((_word('資料與紀錄', 'Data and records'), (
            '/members/security/data-lifecycle', '/members/security/coordination',
            '/members/security/delivery')))
    return tuple(groups)


def page_location(path, query, context, roots, labels):
    """Logical task ownership, independent of URL prefixes or visit history."""
    # The old bookmark opens the same reader and already has its own return action.
    key = '/members/devotional' if path == '/members/reading' else path
    if path == '/members/head':
        task = query.get('task')
        if task == 'published' or not task and query.get('publication'):
            key += '?task=published'
        elif task == 'settings':
            key += '?task=settings'
    elif path == '/members/security/manage' and query.get('task') in {'accounts','teacher-access','study'}:
        key += '?task='+query['task']
    parents = {
        '/members/head?task=published': '/members/head/rosters',
        '/members/head?task=settings': '/members/head',
        '/members/head/availability/manage': '/members/head/availability',
        '/members/head/availability-collections': '/members/head/availability',
        '/members/head/policy-migration': '/members/head?task=settings',
        '/members/availability-collections': '/members/availability',
        '/members/attendance': '/members/rosters',
        '/members/security/manage?task=accounts': '/members/security/manage',
        '/members/security/manage?task=teacher-access': '/members/security/manage',
        '/members/security/manage?task=study': '/members/security/manage',
    }
    if path == '/members/help' and query.get('reader') == 'true':
        key = '/members/help?reader=true'
        parents[key] = '/members/rosters'
        labels = {**labels, key: _word('老師閱表說明', 'Teacher reader guide')}
    if path=='/members/head/rosters' and query.get('mode') in {'cp','custom'}:
        mode=query['mode'];identity=query.get('cp_edit' if mode=='cp' else 'custom_edit','')
        if re.fullmatch(r'DRAFT-[0-9a-f]{32}',identity):
            key=path+'?mode='+mode
            parents[key]=path+'/'+identity
            parents[parents[key]]=path
            labels={**labels,key:_word('重用排表設定','Reuse roster settings') if query.get('custom_copy')=='true' else
                _word('修改排表設定','Edit roster settings')}
    # These creation forms are reached from an actual assigned duty, not an
    # existing request/obligation. "new" must not match the object-ID families.
    for destination in ('/members/exchanges/new','/members/reciprocal/new','/members/cover/new'):
        parents[destination] = '/members'
    aliases = {}
    if '/members/exchanges' in roots and '/members/reciprocal' not in roots:
        aliases['/members/reciprocal'] = '/members/exchanges'
    elif '/members/exchanges' not in roots:
        parents['/members/exchanges'] = '/members'
        parents['/members/reciprocal'] = '/members'
    for suffix in ('identities','transfers','data-lifecycle','attendance','coordination','delivery','deadlines','obligations','occupancy'):
        parents['/members/security/'+suffix] = '/members/security/manage'
    # These are registered object families, not an arbitrary prefix fallback.
    families = (
        (r'/members/head/availability/manage/[^/]+', '/members/head/availability/manage'),
        (r'/members/head/availability/requests/[a-f0-9-]{36}', '/members/head/availability'),
        (r'/members/head/availability-collections/[^/]+', '/members/head/availability-collections'),
        (r'/members/availability-collections/[^/]+', '/members/availability-collections'),
        (r'/members/security/attendance/history/[^/]+', '/members/security/attendance'),
        (r'/members/attendance/history/[^/]+', '/members/attendance'),
        (r'/members/head/exchanges/[^/]+', '/members/head/exchanges'),
        (r'/members/exchanges/[^/]+', '/members/exchanges'),
        (r'/members/head/reciprocal/[^/]+', '/members/head/reciprocal'),
        (r'/members/reciprocal/[^/]+', '/members/reciprocal'),
        (r'/members/head/rosters/[^/]+', '/members/head/rosters'),
    )
    for pattern, parent in families:
        if re.fullmatch(pattern, path):
            parents.setdefault(path, parent)
            break
    match = re.fullmatch(r'(/members/(?:head/)?reciprocal/[^/]+)/(?:planning|return|confirm-return|reversal|waiver)', path)
    if match:
        parents[path] = match[1]
        parents[match[1]] = '/members/head/reciprocal' if path.startswith('/members/head/') else '/members/reciprocal'
    match = re.fullmatch(r'(/members/exchanges/[^/]+)/reversal', path)
    if match:
        parents[path] = match[1]
        parents[match[1]] = '/members/exchanges'
    if path == '/members/cover/new':
        parents[path] = '/members'
    # Peer task views in a roster hub retain its parent identity. The editor's
    # own return action still owns exact mode/history/page context.
    if path == '/members/head/rosters/history':
        parents[path] = '/members/head/rosters'
    chain = [key]
    while chain[-1] in parents and parents[chain[-1]] not in chain:
        chain.append(parents[chain[-1]])
    chain.reverse()
    active = next((aliases.get(route,route) for route in reversed(chain)
        if aliases.get(route,route) in roots), None)
    title = labels.get(key, labels.get(path))
    trail = [(route, labels.get(route, _word('詳情','Details'))) for route in chain]
    root = (key in roots or key in aliases) and key not in parents
    return {'key':key,'title':title,'active':active,'trail':trail,'parent':trail[-2] if len(trail)>1 else None,
        'kind':'root' if root else 'detail' if path not in labels else 'task',
        'originParents':tuple(route for route in chain[:-1])}


def operator_page_location(path, query, labels):
    """Fixed workbench tasks and actual object families, without prefix guesses."""
    mode = query.get('mode') if query.get('mode') in {'cp','custom'} else 'weekly'
    hub = '/rosters' if mode=='weekly' else '/rosters?mode='+mode
    parents = {'/audit':'/prefects','/rosters/history':hub}
    try:
        page=int(query.get('page',1))
    except (TypeError,ValueError):
        page=None
    history=query.get('from_task')=='history' and page is not None and 1<=page<=10000
    if re.fullmatch(r'/rosters/[^/]+',path) and path not in {'/rosters/new','/rosters/history'}:
        parents[path] = '/rosters/history?page='+str(page) if history else '/rosters'
        if history:parents[parents[path]]='/rosters'
    match = re.fullmatch(r'(/rosters/[^/]+)/adjustments',path)
    if match:
        parents[path] = match[1]
        parents[match[1]] = '/rosters'
    key = path
    if path=='/rosters' and mode!='weekly':
        key=hub
        identity=query.get('cp_edit' if mode=='cp' else 'custom_edit','')
        if re.fullmatch(r'DRAFT-[0-9a-f]{32}',identity):
            parents[key]='/rosters/'+identity
            parents[parents[key]]='/rosters'
    names={**labels,'/audit':_word('公平與服務報表','Fairness and service reports'),
        '/rosters/history':_word('草稿與歷史','Drafts and history'),
        '/rosters?mode=cp':'CP Test Revision',
        '/rosters?mode=custom':_word('自訂更表','Custom roster')}
    if key in parents and path=='/rosters':
        names[key]=_word('重用排表設定','Reuse roster settings') if query.get('custom_copy')=='true' else _word('修改排表設定','Edit roster settings')
    chain=[key]
    while chain[-1] in parents and parents[chain[-1]] not in chain:chain.append(parents[chain[-1]])
    chain.reverse()
    active=next((route.split('?',1)[0] for route in reversed(chain) if route.split('?',1)[0] in labels),None)
    trail=[(route,names.get(route,names.get(route.split('?',1)[0],_word('核對更表','Review roster')))) for route in chain]
    return {'key':key,'title':names.get(key),'active':active,'trail':trail,
        'parent':trail[-2] if len(trail)>1 else None,'kind':'root' if len(trail)==1 else 'detail',
        'originParents':tuple(chain[:-1])}


def _feature_search_entries(context):
    """Search only destinations already offered by this role's actual menu."""
    routes, _, _, _, destinations, _ = _navigation_menu(context)
    names = [_routes(ZH_HK), _routes('en')]
    if context['role'] == 'operator':
        from nicegui_app.ui.i18n_catalog import MESSAGES
        from nicegui_app.ui.page_catalog import PAGE_DEFINITIONS
        names = [{page.route: MESSAGES[page.title_key].get(locale, MESSAGES[page.title_key][ZH_HK])
                  for page in PAGE_DEFINITIONS} for locale in (ZH_HK, 'en')]
    synonyms = {
        '/members': '我的值勤 當值 執勤 值班 月曆 日曆 calendar assignment shift',
        '/members/head': '首頁 工作臺 dashboard home',
        '/members/head/rosters': '值班表 當值表 更表 排班 排表 草稿 發布 已發布 班表 版本 比較 常規 自訂 CP schedule publish compare version',
        '/members/head/reports': '報告 統計 時數 服務時數 證明 公平 report hours fairness PDF export',
        '/members/exchanges': '換班與代值 換班 代班 代值 互調 代崗 調更 swap exchange exchanges cover request',
        '/members/reciprocal': '代崗與補當值 互惠代崗 回補 補回當值 補當值 代值與還班 還班 reciprocal cover return duty duties',
        '/members/head/exchanges': '調更 代崗 換班 代班 代值 審批 互調 swap exchange cover approval',
        '/members/head/reciprocal': '補當值 代崗 回補 補回當值 代班 代值 還班 互惠 cover return reciprocal',
        '/members/availability': '不能當值 可出席 請假 問卷 unavailable leave questionnaire',
        '/members/head/availability': '可出席 請假 問卷 收集 unavailable leave questionnaire',
        '/members/head?task=published': '已發布週表 當值表 更表 published roster',
        '/members/head?task=settings': '聯絡人 隊伍設定 協作 審批政策 contact policy collaboration',
        '/members/availability-collections': '登記 可當值日 問卷 questionnaire registration',
        '/members/rosters': '已發布值勤表 當值表 更表 published roster',
        '/members/notifications': '消息 收件匣 未讀 inbox notice unread notification',
        '/members/security': '帳戶 安全 偏好 設定 account security preference settings',
        '/members/security/manage': '帳戶 授權 管理員 老師 學年 隊籍 account access administrator teacher membership',
        '/members/support': '問題 回報 報告 意見 故障 report problem feedback issue support',
        '/members/devotional': '聖經 經文 默想 scripture bible reflection',
        '/members/help': '教學 使用說明 指引 help guide instructions',
        '/audit': '報告 統計 時數 公平 report hours fairness',
        '/rosters': '排班 排表 發布 班表 常規 自訂 CP roster schedule publish',
        '/prefects': '人員 名冊 匯入 member people import',
    }
    return [{'id': hashlib.sha256(destination.encode('utf-8')).hexdigest()[:24],
             'destination': destination, 'label': routes[destination],
             'terms': ' '.join([*(source.get(destination, '') for source in names),
                                synonyms.get(destination, '')])}
            for destination in dict.fromkeys(destinations)]


def _search_labels():
    return {
        'open': _word('找功能', 'Find a feature'),
        'close': _word('關閉搜尋', 'Close search'),
        'placeholder': _word('例如：代崗、時數', 'Try cover or hours'),
        'hint': _word('可用中文或英文搜尋。', 'Search in Chinese or English.'),
        'keyboardHint': _word('按向下鍵選擇，Enter 開啟，Esc 關閉。',
                              'Down arrow to select, Enter to open, Esc to close.'),
        'loading': _word('核對目前可用功能…', 'Checking available features…'),
        'oneResult': _word('找到 {count} 項功能。', '{count} feature found.'),
        'manyResults': _word('找到 {count} 項功能。', '{count} features found.'),
        'empty': _word('找不到相符功能。試試其他名稱或常用詞。', 'No matching features. Try another name or common term.'),
        'unavailable': _word('暫時未能核對可用功能。可在這裏重試。',
                             'Available features could not be checked. You can retry here.'),
        'retry': _word('重新核對可用功能', 'Retry feature lookup'),
        'scopeChanged': _word('登入狀態或可用功能範圍已改變。請關閉搜尋並核對目前身份。',
                              'Your sign-in status or feature access changed. Close the search and check your current access.'),
        'changed': _word('可用功能已變更；請重新搜尋。原頁內容保留。',
                        'Available features changed. Search again; this page is retained.'),
        'results': _word('可用功能', 'Available features'),
        'favorites': _word('常用功能', 'Favourites'),
        'pinHint': _word('可在這個瀏覽器保存最多四項常用功能。', 'Keep up to four favourites in this browser.'),
        'pin': _word('加入常用功能', 'Add to favourites'),
        'unpin': _word('移除常用功能', 'Remove from favourites'),
        'storeUnavailable': _word('暫時無法讀寫常用功能。仍可搜尋及開啟功能。', 'Favourites are unavailable. You can still search and open features.'),
    }


def _render_feature_search():
    from nicegui_app.ui.feature_search import FeatureSearch
    from nicegui_app.ui.preferences import personal_preference_key, personal_preference_store
    search = FeatureSearch(_search_labels())

    sequence = None
    binding = None
    menu_ready = scope_changed = False

    def current_menu():
        context = navigation_context(personal=True)
        if not context:
            raise PermissionError('Feature menu unavailable')
        owner = context.get('preferenceOwner')
        key = personal_preference_key('feature-favourites', owner) if owner else None
        return (context['key'], key), _feature_search_entries(context)

    def refresh(event, action):
        nonlocal sequence, binding, menu_ready, scope_changed
        packet = event.args
        if not isinstance(packet, dict) or type(packet.get('sequence')) is not int:
            return
        opening = action == 'discover'
        if not opening and packet['sequence'] != sequence:
            return
        if opening:
            sequence, binding = packet['sequence'], None
            menu_ready = scope_changed = False
        if scope_changed or (action == 'favorite' and not menu_ready):
            search.run_method('supply', sequence, [], False, [], False, False, scope_changed)
            return
        try:
            current, entries = current_menu()
            if binding is not None and current != binding:
                raise PermissionError('Feature scope changed')
            binding = current
        except PermissionError:
            menu_ready, scope_changed = False, True
            search.run_method('supply', sequence, [], False, [], False, False, True)
            return
        except Exception:
            # An unverified read clears the display, while a retry must still
            # match the previously verified account and role scope.
            menu_ready = False
            search.run_method('supply', sequence, [], False, [], False, False)
            return
        key = current[1]
        saved = []
        store_failed = False
        if key:
            try:
                store = personal_preference_store()
                allowed = {item['id'] for item in entries}
                raw = store.get(key, [])
                if isinstance(raw, list):
                    saved = list(dict.fromkeys(i for i in raw if isinstance(i, str) and i in allowed))[:4]
                if action == 'favorite':
                    item, selected = packet.get('id'), packet.get('selected')
                    if isinstance(item, str) and item in allowed and type(selected) is bool:
                        if selected and item not in saved and len(saved) < 4:
                            saved.append(item)
                        elif not selected and item in saved:
                            saved.remove(item)
                        if saved:
                            store[key] = saved
                        else:
                            store.pop(key, None)
            except (RuntimeError, OSError):
                saved, store_failed = [], True
        menu_ready = True
        search.run_method('supply', sequence, entries, True, saved, bool(key) and not store_failed, store_failed)

    async def follow(event):
        nonlocal menu_ready, scope_changed
        packet = event.args
        if not isinstance(packet, dict) or packet.get('sequence') != sequence:
            return
        if not menu_ready:
            search.run_method('supply', sequence, [], False, [], False, False, scope_changed)
            return
        try:
            current, entries = current_menu()
            if current != binding:
                raise PermissionError('Feature scope changed')
        except PermissionError:
            menu_ready, scope_changed = False, True
            search.run_method('supply', sequence, [], False, [], False, False, True)
            return
        except Exception:
            menu_ready = False
            search.run_method('supply', sequence, [], False, [], False, False)
            return
        destination = next((item['destination'] for item in entries if item['id'] == packet.get('id')), None)
        if not destination:
            menu_ready = False
            search.run_method('supply', sequence, [], False, [], False, False)
            ui.notify(search._props['labels']['changed'], type='warning')
            return
        try:
            closing = await search.run_method('prepareNavigation', sequence, timeout=5)
        except TimeoutError:
            if packet['sequence'] == sequence and not search.is_deleted:
                menu_ready = False
                search.run_method('supply', sequence, [], False, [], False, False)
            return
        if closing is True and packet['sequence'] == sequence:
            await navigate_with_page_guard(destination)

    for action in ('discover', 'refresh', 'favorite'):
        search.on(action, lambda event, kind=action: refresh(event, kind))
    search.on('navigate', follow)
    return search


def _navigation_menu(context):
    """One projection for the sidebar and search, selected by live grants."""
    role = context['role']
    home = {'head': '/members/head', 'teacher': '/members/rosters'}.get(role, '/members')
    routes = _routes()
    secondary_groups = ()
    operator_icons = {}
    if role == 'operator':
        routes, operator_icons, primary, secondary_groups = _operator_navigation()
        home = '/'
    elif context['teamHead']:
        home = '/members/head'
        primary = ('/members/head', '/members/head/rosters', '/members/head/reports',
            '/members', '/members/notifications')
    elif role == 'teacher':
        primary = ('/members/rosters',)
    else:
        primary = ('/members', '/members/exchanges', '/members/availability', '/members/notifications')
    if role != 'operator':
        secondary_groups = _secondary_navigation(context)
        if context['teamHead'] and context['systemAdministrator']:
            secondary_groups += ((_word('系統管理', 'System administration'), ('/members/security/manage',)),)
        guides = (('/members/help#published-rosters',) if role == 'teacher' else
                  ('/members/help', '/members/help#contacts'))
        if context['teamHead'] and context['systemAdministrator']:
            guides = ('/members/help#system-admin', *guides)
        secondary_groups += ((_word('說明與支援', 'Help and support'),
            (*guides, '/members/support', '/members/devotional')),)
    navigation_roots = tuple(routes) if role == 'operator' else (
        *primary, '/members/security',
        *(destination for _, destinations in secondary_groups for destination in destinations))
    return routes, operator_icons, primary, secondary_groups, navigation_roots, home


def _role_caption(context):
    role, trial = context['role'], context['trial']
    role_label = {'head': 'Head', 'member': _word('成員 A', 'Member A') if trial else _word('成員', 'Member'),
        'member_counterpart': _word('成員 B', 'Member B'), 'teacher': _word('老師', 'Teacher'),
        'system_administrator': _word('管理員', 'Administrator'),
        'operator': _word('Head · 本機維護', 'Head · Local maintenance')}[role]
    if (year := context.get('studyWorkYear')) is not None:
        role_label += _word(f' · 導學風紀隊 {year}–{year+1}', f' · Study Prefects {year}–{year+1}')
    return role_label


def render(root, title, *, dark_mode, context=None, on_language_toggle=None):
    """Add one consistent shell without mounting or changing domain controls."""
    context = navigation_context() if context is None else context
    if context is None:
        return False
    role, key = context['role'], context['key']
    ui.context.client._sy_navigation_role_key = (role, key)
    trial = context['trial']
    request = ui.context.client.request
    routes, operator_icons, primary, secondary_groups, navigation_roots, home = _navigation_menu(context)
    path = request.url.path
    if role == 'operator' and path == '/rosters/history':
        title = _word('草稿與歷史', 'Drafts and history')
    location = (operator_page_location(path, request.query_params, routes) if role=='operator' else
        page_location(path, request.query_params, context, navigation_roots, routes))
    active = location['active']
    trail = location['trail']
    if location['title']:
        title = location['title']
    caption = _word('詳情', 'Details') if len(trail) > 1 and trail[-2][1] == title else title
    trail[-1] = (trail[-1][0], caption)
    if role == 'operator' and path == '/rosters/history':
        mode = request.query_params.get('mode')
        if mode in {'cp', 'custom'}:
            trail = [(('/rosters?mode=' + mode) if destination == '/rosters' else destination, caption)
                for destination, caption in trail]
    # Original operator detail pages already own their precise return buttons.
    # Keep those domain controls rather than duplicating a guessed global Back.
    parent = trail[-2] if len(trail) > 1 and role != 'operator' else None
    root.classes('trial-navigation-enabled', remove='max-w-3xl')
    root.props(f'data-trial-role={role}')
    ui.add_css(Path(__file__).with_suffix('.css').read_text(encoding='utf8'))
    # Reuse the existing in-place preference owner, without mounting the shell
    # or its compatibility styles. One dark_mode instance owns this page.
    from nicegui_app.ui.shell import (
        _current_theme_control, _toggle_theme_in_place,
        _render_system_theme_resolver, _install_theme_control_runtime,
        _sign_out, _reload_after_preference_change,
    )
    from nicegui_app.ui.i18n import language_switch_copy, toggle_locale
    from nicegui_app.ui.theme import theme_preference
    theme_controls = {'buttons': [], 'busy': False}

    # A questionnaire owns a live draft. Update the labels on its existing
    # controls so a language switch never remounts the page or loses focus.
    captions, menu_items, headings, crumbs = [], {}, {}, {}

    def local(node, zh, en, *attributes):
        def apply():
            value = _word(zh, en)
            if not attributes:
                node.set_text(value)
            for attribute in attributes:
                node.props[attribute] = value
        apply()
        if on_language_toggle:
            captions.append(apply)
        return node

    async def change_language():
        if on_language_toggle is None or not on_language_toggle(refresh_navigation):
            await _reload_after_preference_change(toggle_locale)

    with root:
        local(ui.link(target='#main-content'), '跳至主要內容', 'Skip to main content').classes('trial-skip-link').props('data-testid=trial-skip-link tabindex=0')
        with ui.element('header').classes('trial-global-bar').props('data-testid=trial-global-bar'):
            with ui.row().classes('trial-global-start'):
                with guarded_navigation_link(local(ui.link(target=home).classes('trial-global-brand'),
                        '服事經緯首頁', 'Service Weave home', 'aria-label')):
                    render_service_weave_mark()
                    mobile_brand = local(ui.label(), '服事經緯', 'Service Weave').classes('trial-mobile-name').props(f'lang={current_locale()}')
            with local(ui.element('nav').classes('trial-global-actions'), '網站操作', 'Site controls', 'aria-label'):
                search = _render_feature_search()
                from nicegui_app.ui.product_tour import render_product_tour
                render_product_tour(context, path, request.query_params, home)
                language, language_action = language_switch_copy(compact=False)
                with ui.button(on_click=change_language).props(
                        f'flat no-caps data-testid=member-language aria-label="{attr(language_action)}" '
                        f'title="{attr(language_action)}"') as language_button:
                    full = ui.label(language).classes('trial-language-full')
                    short = ui.label('EN' if language == 'English' else language).classes('trial-language-short').props('aria-hidden=true')
                if role != 'operator':
                    with guarded_navigation_link(local(ui.link(target='/members/security').props(
                            'data-trial-primary data-testid=trial-personal-settings'), '個人設定', 'Personal settings', 'aria-label')):
                        ui.icon('person_outline').classes('trial-personal-icon').props('aria-hidden=true')
                        local(ui.label(), '個人設定', 'Personal settings').classes('trial-personal-label')
                with ui.element('details').classes('trial-site-settings').props(
                        'open data-testid=trial-site-settings'):
                    with local(ui.element('summary').classes('trial-settings-toggle').props(
                            'data-testid=trial-settings-toggle'), '網站設定', 'Site settings', 'aria-label'):
                        ui.icon('tune').props('aria-hidden=true')
                        local(ui.label(), '網站設定', 'Site settings').classes('trial-settings-label')
                        ui.icon('expand_more').classes('trial-settings-chevron').props('aria-hidden=true')
                    with ui.element('div').classes('trial-settings-controls'):
                        icon, label, is_dark = _current_theme_control()
                        theme_button = ui.button(icon=icon,
                            on_click=lambda: _toggle_theme_in_place(dark_mode, theme_controls)).classes(
                                'trial-theme-control').props(
                                f'flat aria-label="{attr(label)}" title="{attr(label)}" '
                                f'aria-pressed={str(is_dark).lower()} data-testid=trial-theme-control '
                                'data-sy-theme-toggle data-sy-theme-pressed=true '
                                f'data-theme-preference={theme_preference()} '
                                f'data-action-light="{attr(_word("切換至淺色模式", "Switch to light mode"))}" '
                                f'data-action-dark="{attr(_word("切換至深色模式", "Switch to dark mode"))}"')
                        theme_controls['buttons'].append((theme_button, False, None))
                        from nicegui_app.ui.site_appearance import render_site_appearance
                        if on_language_toggle:
                            with ui.element('div').style('display:contents') as appearance:
                                render_site_appearance()
                        else:
                            render_site_appearance()
                        from nicegui_app.ui.music import render_page_music_control
                        render_page_music_control(context.get('musicContext') or (
                            'weekly' if '/rosters' in path else 'devotional' if 'devotional' in path else 'dashboard'))
                        guarded_navigation_link(local(ui.link(target='/auth/member/help'), '登入協助', 'Sign-in help').props('data-testid=trial-sign-in-help'))
                        # Clear sensitive browser-owned editors even if the socket has already dropped.
                        local(ui.button(), '登出', 'Sign out').props('flat data-testid=member-sign-out').on(
                            'click', _sign_out, js_handler="""() => {
                                if (window.__syInvalidateAuthSession) window.__syInvalidateAuthSession();
                                else emit();
                            }""")
        with ui.element('header').classes('trial-site-header').props('data-testid=trial-site-header'):
            with ui.row().classes('trial-site-identity'):
                with ui.element('button').classes('trial-navigation-toggle').props(
                        'type=button hidden aria-expanded=true aria-controls=trial-sidebar-panel '
                        'data-testid=trial-navigation-toggle'):
                    ui.icon('chevron_left').props('aria-hidden=true')
                with guarded_navigation_link(local(ui.link(target=home).classes('trial-brand-link'),
                        '服事經緯首頁', 'Service Weave home', 'aria-label')):
                    render_service_weave_mark(test_id='trial-site-mark')
                    with ui.column().classes('trial-brand-copy gap-0'):
                        ui.label('服事經緯').classes('trial-brand-name')
                        ui.label('Service Weave').classes('trial-brand-en')
            with ui.element('div').classes('trial-sidebar-panel').props(
                    'id=trial-sidebar-panel data-testid=trial-sidebar-panel'):
                with ui.row().classes('trial-drawer-heading'):
                    with local(ui.element('button').classes('trial-drawer-close').props(
                            'type=button data-testid=trial-drawer-close'), '關閉導覽', 'Close navigation', 'aria-label'):
                        ui.icon('close').props('aria-hidden=true')
                    local(ui.label(), '功能導覽', 'Navigation')
                with local(ui.element('nav').classes('trial-primary-navigation').props(
                        'data-testid=trial-primary-navigation'), '主要導覽', 'Main navigation', 'aria-label'):
                    icons = {'/members/head': 'space_dashboard', '/members': 'event_available',
                        '/members/head/rosters': 'table_chart', '/members/head/rosters/history': 'history',
                        '/members/head/reports': 'analytics',
                        '/members/notifications': 'notifications_none', '/members/exchanges': 'swap_horiz',
                        '/members/reciprocal': 'history',
                        '/members/availability': 'date_range', '/members/security': 'admin_panel_settings',
                        '/members/help': 'help_outline', '/members/rosters': 'calendar_month',
                        '/members/support': 'campaign', '/members/devotional': 'menu_book',
                        '/members/security/manage': 'manage_accounts',
                        '/members/security/manage?task=study': 'groups',
                        '/members/security/manage?task=accounts': 'manage_accounts',
                        '/members/security/manage?task=teacher-access': 'admin_panel_settings',
                        '/members/head?task=published': 'calendar_month',
                        '/members/head?task=settings': 'manage_accounts',
                        '/members/availability-collections': 'fact_check',
                        '/members/help#contacts': 'badge', '/members/help#system-admin': 'help_outline',
                        '/members/help#published-rosters': 'help_outline',
                        '/members/security/identities': 'badge', '/members/security/data-lifecycle': 'inventory_2',
                        '/members/head/exchanges': 'swap_horiz', '/members/head/availability': 'date_range',
                        '/members/head/availability/manage': 'date_range',
                        '/members/head/availability-collections': 'fact_check',
                        '/members/head/reciprocal': 'swap_horiz', '/members/head/memberships': 'groups',
                        '/members/head/departures': 'person_remove', '/members/security/transfers': 'compare_arrows',
                        '/members/security/coordination': 'badge', '/members/security/delivery': 'notifications_none',
                        '/members/security/attendance': 'event_available', '/members/security/deadlines': 'date_range',
                        '/members/security/obligations': 'inventory_2', '/members/security/occupancy': 'calendar_month'}
                    def render_link(destination):
                        label = routes[destination]
                        with ui.link(target=destination).props(
                                f'data-trial-primary aria-label="{attr(label)}" title="{attr(label)}"') as link:
                            # Markup is fixed source-owned geometry, never user content.
                            if role == 'operator':
                                ui.icon(operator_icons[destination]).props('aria-hidden=true').classes('trial-nav-art')
                            else:
                                ui.html(navigation_icon(icons[destination]), sanitize=False).classes('trial-nav-art')
                            link_caption = ui.label(label).classes('trial-nav-label')
                            tip = ui.tooltip(label).props('anchor="center right" self="center left"').classes('trial-nav-tooltip')
                        menu_items[destination] = link, link_caption, tip
                        link.on('focusin', lambda event, tooltip=tip: tooltip.run_method('show'))
                        link.on('focusout', lambda event, tooltip=tip: tooltip.run_method('hide'))
                        if destination == active:
                            link.props('aria-current=page')
                        guarded_navigation_link(link)
                    for destination in primary:
                        render_link(destination)
                    for group_name, destinations in secondary_groups:
                        # Administration details stay searchable from any Head page.
                        # Show those groups within their own workspace.
                        if (context['teamHead'] and not path.startswith('/members/security/')
                                and len(destinations) > 1 and destinations[0].startswith('/members/security/')):
                            continue
                        if len(destinations) == 1 and routes[destinations[0]] == group_name:
                            render_link(destinations[0])
                            continue
                        with ui.element('details').classes('trial-navigation-group').props(
                                f'data-testid=trial-navigation-group title="{attr(group_name)}"' + (' open' if active in destinations else '')) as group:
                            with ui.element('summary').classes('trial-navigation-group-title'):
                                headings[destinations] = group, ui.label(group_name).classes('trial-nav-label')
                            for destination in destinations:
                                render_link(destination)
                with ui.row().classes('trial-session-actions'):
                    role_caption = ui.label(_role_caption(context)).classes('trial-role-label')
                    if context.get('maintenance'):
                        returning = role == 'operator'
                        label = _word('返回 Head 工作台', 'Back to Head workspace') if returning else _word('本機維護', 'Local maintenance')
                        maintenance = ui.button(label, icon='arrow_back' if returning else 'build',
                            on_click=lambda: navigate_with_page_guard('/local/maintenance')).props(
                                f'flat no-caps align=left data-testid=trial-maintenance aria-label="{attr(label)}" title="{attr(label)}"')
                    if trial:
                        label = _word('切換試用角色', 'Switch trial role')
                        with guarded_navigation_link(ui.link(target='/local').props(
                                f'data-testid=trial-switch-role aria-label="{attr(label)}" title="{attr(label)}"')) as switch:
                            ui.html(navigation_icon('switch_account'), sanitize=False).classes('trial-nav-art')
                            switch_label = ui.label(label).classes('trial-nav-label')
        with ui.element('div').classes('trial-page-trail'):
            with local(ui.element('nav').classes('trial-breadcrumbs').props(
                    'data-testid=trial-breadcrumbs'), '目前位置', 'Breadcrumbs', 'aria-label'):
                with ui.element('ol'):
                    for index, (destination, label) in enumerate(trail):
                        with ui.element('li'):
                            if index == len(trail) - 1:
                                # The current location is context, not a link that
                                # can discard query-bound editor or filter state.
                                current_crumb = ui.label(label).props('aria-current=page')
                            else:
                                crumbs[destination] = guarded_navigation_link(ui.link(label, destination))
            back = guarded_navigation_link(ui.link((_word('返回', 'Back to')+' '+parent[1]) if parent else _word('返回', 'Back'), parent[0] if parent else home).classes('trial-context-back').props('data-testid=trial-context-back'))
            back.set_visibility(parent is not None)
        _render_system_theme_resolver()
    _install_theme_control_runtime()
    from nicegui_app.ui.inbox_navigation import InboxOrigin
    inbox_origin = InboxOrigin.from_task(request) if role != 'operator' and location['kind'] == 'detail' else None
    origin_parents = location['originParents'] if location else ()
    if inbox_origin:
        origin_parents = (*origin_parents, '/members/notifications')
    def navigation_labels(heading, words):
        return {'title': heading, 'labels': words, 'navigationUnavailable': _navigation_unavailable(),
            'back': _word('返回', 'Back to'), 'fallbackLabel': words.get(parent[0], parent[1]) if parent else '',
            'head': _word('Head 工作台', 'Head workbench'), 'inbox': _word('原通知檢視', 'this inbox view'),
            'expand': _word('展開側邊欄', 'Expand sidebar'), 'collapse': _word('收起側邊欄', 'Collapse sidebar'),
            'openNavigation': _word('開啟導覽', 'Open navigation'), 'closeNavigation': _word('關閉導覽', 'Close navigation')}

    def refresh_navigation(heading):
        from nicegui_app.ui.i18n import render_locale
        from nicegui_app.ui.music import _music_state_callback_script
        with render_locale(current_locale()):
            # Relabel existing destinations only. This never changes the scope
            # of a menu, navigates, or reuses a grant for an operation.
            words, _, _, groups, _, _ = _navigation_menu(context)
            for apply in captions:
                apply()
            mobile_brand.props['lang'] = current_locale()
            caption, action = language_switch_copy(compact=False)
            full.set_text(caption)
            short.set_text('EN' if caption == 'English' else caption)
            language_button.props.update({'aria-label': action, 'title': action})
            search.props['labels'] = _search_labels()
            for destination, (item, text, tip) in menu_items.items():
                value = words[destination]
                text.set_text(value)
                tip.set_text(value)
                item.props.update({'aria-label': value, 'title': value})
            for name, links in groups:
                if links in headings:
                    group, label = headings[links]
                    group.props['title'] = name
                    label.set_text(name)
            for destination, crumb in crumbs.items():
                crumb.set_text(words.get(destination, _word('詳情', 'Details')))
            current_crumb.set_text(heading)
            role_caption.set_text(_role_caption(context))
            if context.get('maintenance'):
                name = _word('返回 Head 工作台', 'Back to Head workspace') if role == 'operator' else _word('本機維護', 'Local maintenance')
                maintenance.set_text(name)
                maintenance.props.update({'aria-label': name, 'title': name})
            if trial:
                name = _word('切換試用角色', 'Switch trial role')
                switch_label.set_text(name)
                switch.props.update({'aria-label': name, 'title': name})
            theme_button.props.update({'data-action-light': t('theme_switch_to_light'),
                                       'data-action-dark': t('theme_switch_to_dark')})
            appearance.clear()
            with appearance:
                render_site_appearance()
            message = json.dumps(navigation_labels(heading, words), ensure_ascii=True)
            ui.run_javascript(f'''(() => {{
                const root = document.querySelector('.trial-navigation-enabled');
                root?.dispatchEvent(new CustomEvent('sy-navigation-labels', {{detail:{message}}}));
                const trigger = root?.querySelector('[data-testid=page-music-button]');
                if (trigger) ({_music_state_callback_script()})(trigger.dataset.musicState);
            }})()''')

    config = {'key': key, 'role': role, 'home': home, **navigation_labels(title, routes),
        'primary': navigation_roots,
        'operatorRoutes': tuple(routes) if role == 'operator' else (),
        'utilityRoutes': ('/auth/member/help', '/local') if trial else ('/auth/member/help',),
        'parent': parent[0] if parent else None,
        'entryKind': location['kind'] if location else ('root' if path in navigation_roots else 'detail'),
        'originParents': origin_parents,
        'inboxOrigin': {'view': inbox_origin.href(), 'back': inbox_origin.href(focus=True),
            'focus': inbox_origin.focus, 'label': _word('原通知檢視', 'this inbox view')} if inbox_origin else None}
    payload = json.dumps(config, ensure_ascii=True).replace('<', '\\u003c')
    ui.add_body_html('<script data-trial-navigation>\n(() => {\nconst config = '+payload+';\n'
        + Path(__file__).with_suffix('.js').read_text(encoding='utf8') + '\n})();</script>', shared=False)
    return True
