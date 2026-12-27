"""Protected annual questionnaires and explicit availability follow-up."""
from nicegui_app.ui.date_display import date_range_text, history_time_text
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.backup_presentation import backup_label
from nicegui_app.ui.business_labels import business_label
from roster_core.command_backup_policy import receipt_backup_valid
from dataclasses import dataclass
from uuid import UUID, uuid4
from urllib.parse import urlencode
from nicegui_app.ui.reference_details import reference_details
from nicegui import run, ui

from nicegui_app.runtime import get_member_portal
from nicegui_app.services.availability_collection_types import collection_id
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.member_surface import surface, L, recheck_access
from nicegui_app.ui.i18n import current_locale, t, toggle_locale
from nicegui_app.ui.availability_form import AvailabilityForm, command_error, labels as form_labels
from nicegui_app.ui.page_routes.member_availability import _pager
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.trial_navigation import guarded_navigation_link
from nicegui_app.ui.availability_tasks import render_head_availability_tasks
from nicegui_app.ui.page_routes.members import _activation_receipt_matches, render_member_activation, render_member_setup_help

INDEX = '/members/availability-collections'

# Keep boundary Tab navigation inside the existing modal, including its
# single-enabled-button state. The dialog owns this listener and its disposal.
_DIALOG_TAB_CYCLE = r'''event => {
    if (event.key !== 'Tab' || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    const controls = [...event.currentTarget.querySelectorAll('button,a[href],input,select,textarea,[tabindex]')]
        .filter(element => element.tabIndex >= 0 && !element.disabled
            && element.getAttribute('aria-disabled') !== 'true' && element.getClientRects().length > 0
            && !element.closest('[hidden],[inert],[aria-hidden="true"]'));
    if (!controls.length) return;
    const first = controls[0], last = controls[controls.length - 1];
    if (document.activeElement === (event.shiftKey ? first : last)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus({preventScroll:true});
    }
}'''


def _contact_caption():
    return L('資料有誤？聯絡 Head', 'Incorrect details? Contact the Head Study Prefect')


def _contact_link():
    return ui.link(_contact_caption(), '/members/help#contacts').classes('min-h-11').props('data-testid=questionnaire-contacts')


def _render_language_control(main):
    if getattr(main, '_trial_navigation_enabled', False):
        return
    from nicegui_app.ui.shell import _reload_after_preference_change
    ui.button(L('English', '中文'), on_click=lambda: _reload_after_preference_change(toggle_locale)).props(
        'flat no-caps data-testid=member-language')


@dataclass(frozen=True)
class _CollectionIntent:
    """Page-owned immutable proposal; reading current state cannot settle it."""
    year_start: int
    command_id: str
    identifier: str | None = None
    expected_version: int | None = None
    is_open: bool = False

    def matches(self, receipt):
        if not isinstance(receipt, dict):
            return False
        identifier = receipt.get('collectionId')
        try:
            valid_id = isinstance(identifier, str) and str(UUID(identifier)) == identifier
        except (ValueError, AttributeError):
            valid_id = False
        version = 1 if self.expected_version is None else self.expected_version + 1
        return (valid_id and (self.identifier is None or identifier == self.identifier)
            and receipt.get('commandId') == self.command_id
            and type(receipt.get('yearStart')) is int and receipt['yearStart'] == self.year_start
            and type(receipt.get('collectionVersion')) is int and receipt['collectionVersion'] == version
            and receipt.get('isOpen') is self.is_open
            and receipt_backup_valid(receipt))


def _collection_result(intent, result):
    if result.get('outcome') == 'committed' and not intent.matches(result.get('receipt')):
        return {'outcome': 'unknown'}
    return result


def _collection_backup_text(receipt):
    return (backup_label(receipt, L('備份已核實。', 'Backup verified.'), L('已提交，備份待處理；保留收據，不要重做。',
          'Committed; backup repair pending. Keep the receipt; do not repeat.')))


def _application_text(application):
    if application and application.get('status') == 'pending':
        return form_labels(current_locale())['applicationPending']
    if application and application.get('status') == 'applied' and isinstance(application.get('afterDays'), list):
        return (L('常規及 Duty Supervisor 的可當值日已生效；CP 另選日子。', 'Regular and Duty Supervisor availability applied; CP days are selected separately.')
            if application['afterDays'] else L('「暫無可當值日」已生效，不能安排常規、Duty Supervisor 或 CP 當值。',
                'No availability applied; Regular, Duty Supervisor and CP cannot be scheduled.'))
    return L('請重新核對可當值日。', 'Availability status needs a current check.')


def _form_style():
    ui.add_css('''
      .availability-form {container:questionnaire / inline-size;width:100%;min-width:0;overflow-wrap:anywhere;line-height:1.6}
      .availability-title,.availability-toolbar,.availability-identity,.availability-identity>div,.availability-counts {
          display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 16px
      }
      .availability-title {justify-content:space-between}
      .availability-form .availability-title h1 {margin:0}
      .availability-form p {margin:6px 0}
      .availability-form p:empty,.availability-draft:empty,.availability-toolbar:empty {display:none}
      .availability-identity {margin:16px 0 0;gap:4px 28px}
      .availability-identity>div {column-gap:8px}
      .availability-form dt,.availability-title>span,.availability-hint,.availability-counter {
          font-size:var(--sy-text-small);color:var(--sy-muted)
      }
      .availability-form dd {font-weight:600;margin:0}
      .availability-content {display:grid;grid-template-columns:minmax(0,1fr);gap:16px;margin-top:24px;align-items:start}
      .availability-content:empty {display:none}
      .availability-form [data-testid=form-current-year] {display:inline-flex;align-items:center;min-height:44px}
      .availability-form form {min-width:0;max-width:42rem}
      .availability-form fieldset {border:0;padding:0;margin:0 0 16px;min-width:0}
      .availability-form legend,.availability-field-label {padding:0;font-weight:650;white-space:normal}
      .availability-form label:not(.availability-field-label) {display:inline-flex;align-items:center;min-height:44px;gap:10px;margin-inline-end:20px}
      .availability-form input {width:20px;height:20px;flex:none;accent-color:var(--sy-button-primary-bg)}
      .availability-form textarea {
          display:block;width:100%;box-sizing:border-box;font:inherit;font-size:16px;padding:10px 12px;
          border:1px solid var(--sy-line-strong);border-radius:var(--sy-radius-control);color:var(--sy-ink);background:var(--sy-surface)
      }
      .availability-form [aria-invalid=true] {outline:2px solid var(--q-negative);outline-offset:2px}
      .availability-form :focus-visible {outline:2px solid var(--sy-focus);outline-offset:2px}
      .availability-form .availability-days {container:week / inline-size;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));background:var(--sy-role-action-soft);margin-block:8px}
      .availability-form .availability-days > label:not(.availability-field-label) {justify-content:center;gap:6px;margin:0;cursor:pointer}
      .availability-days .short-name {display:none}
      .availability-days label:has(:checked) {font-weight:600;color:var(--sy-role-action)}
      .availability-form .availability-counts {margin-top:4px}
      .availability-error {color:var(--q-negative)}
      .availability-counter {margin-inline-start:auto; font-variant-numeric:tabular-nums}
      .availability-private-text {white-space:pre-wrap}
      .availability-draft {margin-top:16px}
      .availability-draft>span {display:block}
      .availability-toolbar {margin-top:12px;align-items:center}
      .availability-form button,.availability-form summary {min-height:44px;padding:9px 0;border:0;color:var(--sy-role-action);background:transparent;font:inherit;font-weight:550;text-align:start;cursor:pointer}
      .availability-form button[type=submit] {padding-inline:16px;border-radius:var(--sy-radius-control);background:var(--sy-button-primary-bg);color:var(--sy-on-accent)}
      .availability-form :is(summary,button[type=button]):hover {text-decoration:underline;text-underline-offset:.2em}
      .availability-form button:disabled {opacity:.6;cursor:default}
      .availability-outcome {min-width:0}
      .availability-form .availability-answers {margin:4px 0 12px}
      .availability-answers>div {display:grid;grid-template-columns:minmax(5rem,30%) minmax(0,1fr);gap:8px;margin-bottom:6px}
      .availability-answers dd {font-weight:400}
      .availability-form [data-testid=form-receipt] {font-size:var(--sy-text-small)}
      @container questionnaire (min-width:54rem) {
          .availability-content {grid-template-columns:minmax(0,5fr) minmax(0,3fr);gap:var(--sy-space-6)}
          .availability-outcome:only-child {grid-column:1/-1;max-width:42rem}
          .availability-outcome:not(:only-child) {border-inline-start:1px solid var(--sy-line);padding-inline-start:var(--sy-space-6)}
      }
      @container week (max-width:42rem) {
          .availability-form .availability-days > label:not(.availability-field-label) {flex-direction:column;padding-block:10px;gap:4px}
          .availability-form:lang(en) .availability-days .long-name {display:none}
          .availability-form:lang(en) .availability-days .short-name {display:block}
      }
      @container week (max-width:17rem) {
          .availability-days .long-name {display:none}
          .availability-days .short-name {display:block}
      }
    ''')
    # This page-lifetime restoration guard retains only a URL, never a form,
    # identity, draft or command. It does not read, poll or authorize anything.
    ui.add_head_html('''<script>addEventListener('pageshow', event => {
      if (event.persisted) location.replace(location.pathname);
    });</script>''', shared=False)


async def _show_setup_help(service, parent):
    # Only check the signed-in person's own activation on a standalone fallback.
    if service is None or getattr(parent, '_trial_navigation_enabled', False):
        return False
    try:
        status = await run.io_bound(service.portal.status)
    except PermissionError:
        status = {}
    if parent.is_deleted:
        return True
    if not status.get('setupRequired'):
        return False
    render_member_setup_help()
    return True


@ui.page(INDEX)
async def availability_collection_index():
    title = t('member_annual_availability_questionnaire')
    with surface(title, home=True) as main:
        if not getattr(main, '_trial_navigation_enabled', False):
            ui.link(L('我的當值', 'My duties'), '/members')
        ui.label(title).classes('text-2xl font-semibold').props('role=heading aria-level=1')
        try:
            service = get_member_portal().availability_collections()
            rows = await run.io_bound(service.own_collections)
        except PermissionError:
            ui.label(L('請重新驗證登入。', 'Verify your sign-in again.')).props('role=alert')
            ui.link(L('成員登入', 'Member sign-in'), '/auth/member?' + urlencode({'returnTo': INDEX}))
            return
        _render_language_control(main)
        if not rows:
            if await _show_setup_help(service, main):
                return
            ui.label(L('暫時沒有問卷。如需登記，請聯絡 Head 核對本學年的名單。',
                'No questionnaire is available. To register, ask the Head to check this year’s list.'))
            return
        from nicegui_app.ui.workflow_navigation import page_shortcuts
        with ui.element('div').classes('member-task-rail w-full').style('max-width:36rem'), page_shortcuts(title):
            for row in rows:
                with guarded_navigation_link(ui.link(target=INDEX + '/' + row.collection_id).props(
                        'data-testid=collection-link')):
                    ui.label(f'{row.year_start}/{row.year_start + 1}').classes('font-semibold')
                    ui.label(L('收集中', 'Open') if row.is_open else L('只供查閱', 'View only')).style('margin-inline-start:auto')


@ui.page(INDEX + '/{identifier}')
async def availability_collection_page(identifier: str):
    form = None

    def change_language(refresh_navigation):
        return form is not None and form.change_header_language(refresh_navigation)

    with surface(L('我的問卷', 'My questionnaire'), home=True, on_language_toggle=change_language) as protected:
        shared_controls = getattr(protected, '_trial_navigation_enabled', False)
        if not shared_controls:
            navigation = ui.row().classes('w-full items-center justify-between gap-2')
            with navigation:
                back = ui.link(L('返回問卷列表', 'Back to collections'), INDEX).classes('inline-flex items-center min-h-11')
        service = None
        try:
            collection_id(identifier)
            service = get_member_portal().availability_collections()
            view = await run.io_bound(service.entry, identifier)
        except (PermissionError, ValueError):
            view = {'state': 'denied'}
        if protected.is_deleted:
            return
        erased = (view.get('response') or {}).get('contentDisposition') == 'LOGICALLY_ERASED'
        if not shared_controls and (view['state'] in ('denied', 'activation_required') or erased):
            with navigation:
                _render_language_control(protected)
        if view['state'] == 'denied':
            if await _show_setup_help(service, protected):
                return
            ui.label(L('未能核對本學年風紀名單。請用校內帳戶登入，或聯絡 Head 核對電郵。',
                'Sign in with your school account, or ask the Head to check your email on this year’s list.')).props('role=alert data-testid=collection-denied')
            ui.link(L('成員登入', 'Member sign-in'), '/auth/member?' + urlencode({'returnTo': INDEX + '/' + identifier}))
            return
        if view['state'] == 'activation_required':
            if not shared_controls:
                guarded_navigation_link(back)
            if view.get('activationReview'):
                heading = ui.label().classes('text-2xl font-semibold').props(
                    'role=heading aria-level=1 data-testid=collection-activation')
                render_member_activation(protected, service.portal, view['activationReview'], heading,
                                         questionnaire=INDEX + '/' + identifier)
                return
            ui.label(L('確認風紀資料', 'Check your details')).classes('text-2xl font-semibold').props(
                'role=heading aria-level=1 data-testid=collection-activation')
            ui.label(f"{view['identity']['displayName']}　{view['identity']['className']}　{view['collection']['yearStart']}/{view['collection']['yearStart']+1}")
            prompt = ui.label(L('資料有誤，請先聯絡 Head 核對。', 'If any details are incorrect, check with the Head before continuing.'))
            command = f'collection-activate:{uuid4().hex}'
            status = ui.label().props('role=status aria-live=polite data-testid=collection-activation-status')
            mutation = MemberMutation(protected, status,
                describe=lambda _: L('帳戶已啟用。', 'Account activated.'),
                validator=_activation_receipt_matches, test_id='collection-activation', concise=True)
            destination = ui.link(L('開啟問卷', 'Open questionnaire'), INDEX + '/' + identifier).props(
                'data-testid=collection-open-form').classes('member-home-action member-home-action--secondary')
            destination.set_visibility(False)

            def presented(_result):
                if mutation.alive() and not destination.is_deleted:
                    destination.set_visibility(True)

            async def activate():
                if mutation.blocked():
                    return
                button.disable()
                try:
                    await mutation.submit(service.activate, (identifier,), dict(
                        expected_collection_version=view['collection']['version'],
                        expected_person_id=view['identity']['personId'],
                        expected_membership_id=view['identity']['membershipId'],
                        expected_person_version=view['identity']['personVersion'],
                        expected_membership_version=view['identity']['membershipVersion'], command_id=command),
                        expected={'kind': 'activation'}, after=presented, result_path=None)
                finally:
                    mutation.activation_controls(button, prompt)

            button = ui.button(L('確認啟用', 'Confirm activation'), on_click=activate).props('data-testid=collection-activate')
            return
        if erased:
            ui.label(L('問卷原文已按資料保留政策移除。已生效的可當值日、隊籍及必要紀錄會另行保留。',
                'Original questionnaire content was disposed under its approved retention policy. Effective availability, membership and minimum proof are retained separately.')).props('data-testid=collection-content-disposed')
            _contact_link()
            return
        _form_style()
        form = AvailabilityForm(service, view, current_locale(), shared_controls=shared_controls).classes('w-full')
        contact = _contact_link()

        year = view['collection']['yearStart']

        def set_tab_title():
            label = L('可當值日問卷', 'Availability questionnaire')
            ui.page_title(f'{year}/{year + 1} · {label}')

        def refresh_labels(refresh_navigation):
            set_tab_title()
            contact.set_text(_contact_caption())
            if refresh_navigation:
                refresh_navigation(L('我的問卷', 'My questionnaire'))
            elif not shared_controls:
                back.set_text(L('返回問卷列表', 'Back to collections'))

        set_tab_title()
        form.refresh_page_labels = refresh_labels


HEAD_INDEX = '/members/head/availability-collections'


@ui.page(HEAD_INDEX)
async def head_collection_index():
    with surface(L('可當值日管理', 'Availability management'), home=True) as main:
        try:
            service = get_member_portal().availability_collections()
            initial = await run.io_bound(service.head_collections)
            await recheck_access(service.recheck_head_access, None, initial['yearStart'])
        except PermissionError:
            if main.is_deleted:return
            ui.label(L('此頁只供有效的 Head 使用。', 'Active, authorized Head access is required.')).props('role=alert data-testid=head-collection-denied')
            return
        if main.is_deleted:return
        initial_year = initial['yearStart']
        render_head_availability_tasks(main, 'collections', blocked=lambda:
            state['denied'] or state['busy'] or state['createOutcome'] in {'submitting', 'unknown'},
            initial_year=initial_year)
        ui.label(L('風紀名單與問卷', 'Prefect list and questionnaire')).classes('text-lg font-semibold').props('role=heading aria-level=2')
        _render_language_control(main)
        status = ui.label().props('role=status aria-live=polite data-testid=head-collection-result')
        state = {'page': 1, 'busy': False, 'createIntent': None, 'createOutcome': None,
                 'total': initial['total'], 'denied': False, 'generation': 0}
        ui.label(L(f'Study Prefects · {initial_year}/{initial_year + 1} 學年',
                   f'Study Prefects · Academic year {initial_year}/{initial_year + 1}')).props('data-testid=collection-year')
        rows = ui.column().classes('w-full gap-3')
        create_recovery = ui.column().classes('w-full').props('data-testid=head-create-recovery')

        def invalidate():
            if state['denied']:return
            message=L('權限已失效；這不表示先前提交已取消。', 'Access is no longer valid; this does not cancel earlier submissions.')
            state.update(denied=True,generation=state['generation']+1,createIntent=None)
            rows.clear()
            pager.clear()
            create_recovery.clear()
            index_actions.clear()
            status.set_text(message)

        ui.context.client.on_delete(lambda: state.update(denied=True,generation=state['generation']+1,createIntent=None))

        def render(data):
            if state['denied']:return
            rows.clear()
            state['page'] = data['page']
            state['total'] = data['total']
            button.set_visibility(not data['total'])
            with rows:
                if not data['items']:
                    ui.label(L('建立問卷後，即可匯入風紀名單。', 'Create a questionnaire to import your prefect list.')).props('role=status tabindex=-1 data-testid=head-collections-empty')
                for item in data['items']:
                    ui.link(f"{item['yearStart']}/{item['yearStart']+1} · " + L('風紀名單與問卷 · ', 'Prefect list and questionnaire · ') + (L('收集中', 'Open') if item['isOpen'] else L('已暫停', 'Closed')),
                        HEAD_INDEX + '/' + item['collectionId']).props('data-testid=head-collection-link')
            pager.clear()
            with pager:
                _pager(data, lambda page: refresh(page=page), prefix='head-collections', alive=lambda: not state['denied'])

        async def refresh(delta=0, *, page=None):
            if state['busy'] or state['denied']:
                return
            state['page'] = page if page is not None else max(1, state['page'] + delta)
            state['generation'] += 1
            generation=state['generation']
            try:
                result=await run.io_bound(service.head_collections, page=state['page'])
                await recheck_access(service.recheck_head_access, None, initial_year)
                if not state['denied'] and generation==state['generation']:render(result)
            except PermissionError:
                invalidate()
            except Exception:
                if not state['denied'] and generation == state['generation']:
                    status.set_text(L('未能更新列表，請重試。', 'Could not refresh the list. Please retry.'))

        def render_create_recovery():
            create_recovery.clear()
            outcome = state['createOutcome']
            if state['denied'] or outcome not in ('unknown', 'committed') or state['createIntent'] is None:
                return
            intent = state['createIntent']
            with create_recovery:
                if outcome == 'unknown':
                    ui.label(L('重試會沿用原先的學年。若問卷已建立，系統會取回原收據；否則會嘗試完成建立。',
                        'Retry uses the same school year. If the collection was created, it retrieves the receipt; otherwise it tries to finish creation.'))
                    ui.label(L('請留在本頁，以便重試剛才的操作。', 'Stay on this page to retry the original operation.'))
                    year = f'{intent.year_start}/{intent.year_start+1}'
                    ui.label(L(f'問卷學年 · {year}', f'Questionnaire school year · {year}'))
                    ui.button(L('重試原建立指令', 'Retry original creation'),
                        on_click=lambda: dispatch_create(intent)).props('outline data-testid=head-create-retry')
                reference_details((L('操作參考編號', 'Command reference'), intent.command_id))

        async def dispatch_create(intent):
            if (state['busy'] or state['denied'] or state['createIntent'] is not intent
                    or state['createOutcome'] not in ('ready', 'unknown')):
                return
            state['busy'] = True
            state['createOutcome'] = 'submitting'
            create_recovery.clear()
            status.set_text(L('正在建立，請等候結果。', 'Creating the collection; wait for the result.'))
            button.disable()
            try:
                receipt = await run.io_bound(service.create_collection, intent.year_start, command_id=intent.command_id)
                result = {'outcome': 'committed', 'receipt': receipt}
            except Exception as error:
                result = command_error(error)
            finally:
                state['busy'] = False
                if not state['denied']:
                    button.enable()
            if state['denied'] or state['createIntent'] is not intent:
                return
            result = _collection_result(intent, result)
            state['createOutcome'] = result['outcome']
            if result['outcome'] == 'denied':
                invalidate()
                return
            if result['outcome'] == 'committed':
                receipt = result['receipt']
                state.update(total=1, page=1, generation=state['generation'] + 1)
                rows.clear()
                pager.clear()
                button.set_visibility(False)
                status.set_text(L('問卷已建立。',
                    'Questionnaire created.') + ' ' + _collection_backup_text(receipt))
                with rows:
                    ui.link(L('匯入名單及管理問卷', 'Import list and manage questionnaire'),
                            HEAD_INDEX + '/' + receipt['collectionId']).props('data-testid=head-collection-link')
            elif result['outcome'] in ('not_committed', 'invalid'):
                status.set_text(L('此次建立未提交。請核對現有問卷及學年，再決定下一步。',
                    'This creation was not committed. Check existing collections and the year before proceeding.'))
            else:
                state['createOutcome'] = 'unknown'
                status.set_text(L('原建立結果未確認；請明確重試原指令，不要另建指令。',
                    'The original creation outcome is unknown; explicitly retry that command before creating another.'))
            render_create_recovery()

        async def create():
            if state['busy'] or state['denied']:
                return
            if state['createOutcome'] == 'unknown':
                render_create_recovery()
                return
            intent = _CollectionIntent(initial_year, f'collection-create:{uuid4().hex}')
            state.update(createIntent=intent, createOutcome='ready')
            await dispatch_create(intent)

        pager = ui.column().classes('w-full')
        with ui.row().classes('w-full items-center gap-2') as index_actions:
            button = ui.button(L('建立問卷（先暫停收集）', 'Create closed collection'), on_click=create).props('data-testid=collection-create')
            ui.button(L('重新核對', 'Refresh'), on_click=lambda: refresh()).props('outline')
        render(initial)


def _progress_row(item, show):
    from nicegui_app.ui.member_profile_settings import classification_label
    with ui.element('tr').props('data-testid=head-expected-row'):
        with ui.element('th').props('scope=row'):
            ui.label(item['displayName'])
            ui.label(item['className']).classes('registration-class')
        with ui.element('td'):
            if item['revision']:
                label = L('查看回覆', 'View response') if item['expected'] else L('查看過往回覆', 'View past response')
                ui.button(label, on_click=lambda e: show(item['personId'], e.sender)).props('flat data-testid=head-view-response')
            else:
                ui.label(L('尚未提交', 'No submission'))
            if item['revision'] and item['expected']:
                availability = {'awaiting_response': '—',
                    'content_disposed': L('原回覆已移除', 'Response removed'),
                    'none_available': L('暫無可當值日', 'No available days'),
                    'application_pending': L('可當值日待處理', 'Availability pending'),
                    'applied': L('已生效', 'Applied')}
                ui.label(availability.get(item.get('availabilityStatus'), L('請核對', 'Review'))).props(
                    'data-testid=head-availability-status')
            if item['pendingReduction']:
                ui.link(L('查看更改申請', 'View request'), '/members/head/availability')
                reference_details((L('申請參考編號', 'Request reference'), item['pendingReduction']['id']))
        if not item['expected']:
            with ui.element('td').props('colspan=2'):
                ui.label(L('已不在收集名單內', 'Outside the current list'))
            return
        with ui.element('td'):
            access = {'not_activated': L('尚未啟用', 'Not activated'), 'active': L('已啟用', 'Active'),
                      'unavailable': L('登入不可用', 'Access unavailable'), 'not_listed': L('待匯入名單', 'Not on list')}
            ui.label(L('未設定電郵', 'Email needed') if item['binding'] == 'unmapped' and item['access'] != 'not_listed'
                     else access[item['access']])
        with ui.element('td'):
            projection = item['classification']
            ui.link(classification_label(projection['effective']) +
                    (L(' · Head 調整', ' · Head adjustment') if projection['manual'] else ''),
                    '/members/head/memberships?' + urlencode({'person_id': item['personId'],
                                                            'membership_id': item['membershipId']})).props(
                'data-testid=head-person-classification').tooltip(L('核對或調整分類', 'Review or adjust classification'))


@ui.page(HEAD_INDEX + '/{identifier}')
async def head_collection_page(identifier: str):
    with surface(L('Head 問卷進度', 'Head collection progress'), home=True) as main:
        if not getattr(main, '_trial_navigation_enabled', False):
            ui.link(L('返回問卷進度', 'Back to questionnaire progress'), HEAD_INDEX)
        try:
            service = get_member_portal().availability_collections()
            initial = await run.io_bound(service.expected, identifier)
            await recheck_access(service.recheck_head_access, identifier)
        except (PermissionError, ValueError):
            if main.is_deleted:return
            ui.label(L('此問卷不可用，或權限已失效。', 'This collection is unavailable or access is no longer valid.')).props('role=alert data-testid=head-collection-denied')
            return
        if main.is_deleted:return
        ui.label(f"{initial['collection']['yearStart']}/{initial['collection']['yearStart']+1} · " + L('風紀名單與問卷', 'Prefect list and questionnaire')).classes('text-2xl font-semibold').props('role=heading aria-level=1')
        _render_language_control(main)
        from nicegui_app.ui.member_registration import registration_panel
        main.classes('registration-page')
        tools = ui.column().classes('w-full gap-1')
        progress = ui.column().classes('w-full gap-3')
        with progress:
            status = ui.label().props('role=status aria-live=polite data-testid=head-collection-result')
            summary = ui.element('div').classes('registration-counts').props(
                'role=status aria-live=polite data-testid=head-collection-counts')
            switches = ui.row().classes('registration-switches items-center gap-2')
            filters = ui.row().classes('registration-filters w-full items-center gap-2')
            application_controls = ui.column().classes('w-full').props('data-testid=head-application-recovery')
            change_recovery = ui.column().classes('w-full').props('data-testid=head-change-recovery')
            details = ui.column().classes('w-full gap-2').props('tabindex=-1 data-testid=head-response-detail')
            rows = ui.column().classes('registration-grid w-full').props('tabindex=0')
            pager = ui.column().classes('w-full')
        state = {'context': initial['collection'], 'contextFresh': True, 'page': 1, 'busy': False, 'generation': 0,
                 'changeIntent': None, 'changeOutcome': None, 'changeDialog': None,
                 'denied': False, 'applicationIntent': None, 'applicationOutcome': None, 'applicationDialog': None}

        def invalidate():
            if state['denied']:return
            message = L('權限已失效，內容已移除。', 'Access is no longer valid. Content removed.')
            clear_suggestions()
            state['denied'] = True
            state['generation'] += 1
            clear_registration()
            tools.clear()
            filters.clear()
            progress.set_visibility(True)
            state['applicationIntent'] = None
            state['changeIntent'] = None
            change_dialog = state['changeDialog']
            if change_dialog is not None:
                change_dialog.submit(False)
                change_dialog.clear()
                change_dialog.close()
                state['changeDialog'] = None
            dialog = state['applicationDialog']
            if dialog is not None:
                dialog.submit(False)
                dialog.clear()
                dialog.close()
                state['applicationDialog'] = None
            rows.clear(); pager.clear(); details.clear(); application_controls.clear(); change_recovery.clear(); summary.clear()
            status.set_text(message)

        ui.context.client.on_delete(lambda: state.update(denied=True, generation=state['generation']+1,
            applicationIntent=None, applicationDialog=None, changeIntent=None, changeDialog=None))

        def render_application_recovery():
            application_controls.clear()
            if state['denied'] or state['applicationIntent'] is None:
                return
            intent = state['applicationIntent']
            with application_controls:
                if state['applicationOutcome'] == 'committed':
                    reference_details((L('操作參考編號', 'Command reference'), intent['commandId']))
                    return
                if state['applicationOutcome'] != 'unknown':
                    return
                ui.label(L('原套用結果未確認。只可明確重試同一指令；這可能回傳原收據或完成尚未提交的工作。',
                    'The original application outcome is unknown. An explicit retry uses that command; it may return its receipt or complete work not yet committed.'))
                ui.label(L('原指令只保留在本頁；重新載入或離開後，不保證能找回。',
                    'The original command is retained only on this page; recovery after reload or navigation is not guaranteed.')).classes('text-sm')
                revision = intent['responseRevision']
                ui.label(L(f'原回覆版本 · v{revision}', f'Original response · v{revision}')).classes('text-sm')
                ui.button(L('重試原套用指令', 'Retry original application'),
                    on_click=lambda: dispatch_application(intent)).props('outline data-testid=head-application-retry')
                reference_details((L('操作參考編號', 'Command reference'), intent['commandId']))

        async def dispatch_application(intent):
            if (state['busy'] or state['denied'] or state['applicationIntent'] is not intent
                    or state['applicationOutcome'] not in ('ready', 'unknown')):
                return
            state['busy'] = True
            state['applicationOutcome'] = 'submitting'
            application_controls.clear()
            try:
                receipt = await run.io_bound(service.resolve_application, identifier, intent['personId'],
                    expected_response_revision=intent['responseRevision'],
                    expected_membership_version=intent['membershipVersion'],
                    preview_fingerprint=intent['fingerprint'], command_id=intent['commandId'])
                result = {'outcome': 'committed', 'receipt': receipt}
            except Exception as error:
                result = command_error(error)
            finally:
                state['busy'] = False
            if state['denied']:
                return
            if result['outcome'] == 'denied':
                invalidate()
                status.set_text(L('權限已失效；這不表示原套用已取消。', 'Access is no longer valid; this does not mean the original application was cancelled.'))
                return
            receipt = result.get('receipt') or {}
            if (result['outcome'] == 'committed' and receipt.get('commandId') == intent['commandId']
                    and receipt.get('collectionId') == identifier and receipt.get('personId') == intent['personId']
                    and receipt.get('responseRevision') == intent['responseRevision']
                    and receipt_backup_valid(receipt)):
                state['applicationOutcome'] = 'committed'
                message = _application_text(receipt.get('application')) + ' ' + backup_label(receipt,
                    L('備份已核實。', 'Backup verified.'),
                    L('已提交，備份待處理，請保留收據。', 'Saved. Keep the receipt until the backup is ready.'))
                status.set_text(message)
                state['contextFresh'] = False
                refreshed = await refresh(preserve_result=True)
                if not refreshed and not state['denied'] and not state['contextFresh'] and state['applicationIntent'] is intent:
                    status.set_text(message + ' ' + L('名單未更新，請按「搜尋／核對」。',
                        'Select Search / refresh to update the list.'))
            elif result['outcome'] in ('not_committed', 'invalid'):
                state['applicationOutcome'] = 'not_committed'
                status.set_text(L('此次套用未提交。請重新核對目前回覆及安排，再決定下一步。',
                    'This application was not committed. Review the current response and arrangements before proceeding.'))
            else:
                state['applicationOutcome'] = 'unknown'
                status.set_text(L('暫時未能確認套用結果；不要另建套用指令。', 'The application outcome is unknown; do not create another application command.'))
            render_application_recovery()

        async def review_application(person_id, person_label):
            if state['busy'] or state['denied'] or state['applicationDialog'] is not None:
                return
            if state['applicationOutcome'] == 'unknown':
                status.set_text(L('請先核對原套用結果，或明確重試原指令。', 'Resolve the original application outcome first, or explicitly retry that command.'))
                render_application_recovery()
                return
            state['busy'] = True
            state['generation'] += 1
            generation = state['generation']
            try:
                preview = await run.io_bound(service.head_application_preview, identifier, person_id)
                await recheck_access(service.recheck_head_access, identifier)
            except PermissionError:
                invalidate()
                return
            except Exception:
                if not state['denied'] and generation == state['generation']:
                    status.set_text(L('未能核對可當值日，尚未套用這份回覆。', 'Could not review pending availability; no change was applied.'))
                return
            finally:
                state['busy'] = False
            if state['denied'] or generation != state['generation']:
                return
            from nicegui_app.ui.i18n import day_label
            with ui.dialog().props('role=alertdialog').on('keydown', js_handler=_DIALOG_TAB_CYCLE) as dialog, ui.card().classes('w-full max-w-xl'):
                state['applicationDialog'] = dialog
                title = ui.label(L('核對可當值日', 'Review pending availability')).classes('font-semibold')
                ui.label(person_label)
                ui.label(f"v{preview['responseRevision']} · " + L('隊籍版本 ', 'Membership version ') + str(preview['membershipVersion']))
                for label, days in ((L('目前：', 'Current: '), preview['currentDays']),
                                    (L('回覆要求：', 'Requested: '), preview['desiredDays'])):
                    ui.label(label + (' · '.join(day_label(day) for day in days) or L('暫無可當值日', 'No available weekday')))
                names = {'fixed_assist_day': L('Assist. in charge 固定當值日', 'Fixed Assist. in charge day'),
                         'published_assignment': L('已發布的當值安排', 'Published assignment'),
                         'pending_reduction': L('另有更改可當值日的申請待批', 'Another pending availability reduction')}
                for conflict in preview['conflicts']:
                    ui.label(names.get(conflict.get('kind'), L('安排須重新核對', 'Arrangement needs review')))
                    if conflict.get('kind') == 'fixed_assist_day':
                        ui.label(day_label(conflict['weekday'])).classes('text-sm')
                    elif conflict.get('kind') == 'published_assignment':
                        ui.label(f"{date_range_text(conflict['date'], conflict['date'])} · {business_label(conflict['post'], conflict.get('postLabel'), conflict.get('postLabelZh'))} · v{conflict['version']}").classes('text-sm')
                        reference_details((L('更表參考編號', 'Roster reference'), conflict['scheduleId']))
                    elif conflict.get('kind') == 'pending_reduction':
                        ui.label(f"v{conflict['requestVersion']}").classes('text-sm')
                        reference_details((L('申請參考編號', 'Request reference'), conflict['requestId']))
                        ui.link(L('審核更改可當值日的申請', 'Open existing availability reviews'),
                            '/members/head/availability')
                if preview['canApply']:
                    description = ui.label(L('核對日子及版本後再套用；結果以處理狀態為準。',
                        'Review the days and versions before applying; check the processing result.'))
                else:
                    description = ui.label(L('先按既有流程處理以上安排，再回來重新核對。此視窗不會取消安排或代替批准。',
                        'Resolve these arrangements through the existing workflows, then review again. This dialog does not cancel assignments or replace approval.'))
                dialog.props(f'aria-labelledby={title.html_id} aria-describedby={description.html_id}')
                ui.button(L('關閉', 'Close'), on_click=lambda: dialog.submit(False)).props('outline')
                apply = ui.button(L('確認套用這份回覆', 'Apply this reviewed response'),
                    on_click=lambda: dialog.submit(True)).props('data-testid=head-application-confirm')
                if not preview['canApply']:
                    apply.disable()
            # Let Quasar finish its own close/refocus before removing the owner.
            # Client deletion still owns cleanup when a hide event cannot arrive.
            dialog.on('hide', lambda: dialog.delete() if not dialog.is_deleted else None)
            try:
                confirmed = await dialog
            finally:
                if state['applicationDialog'] is dialog:
                    state['applicationDialog'] = None
                if not dialog.is_deleted:
                    dialog.close()
            if (confirmed is not True or not preview['canApply'] or state['denied']
                    or generation != state['generation']):
                return
            intent = {'personId': person_id, 'responseRevision': preview['responseRevision'],
                      'membershipVersion': preview['membershipVersion'], 'fingerprint': preview['fingerprint'],
                      'commandId': f'availability-apply:{uuid4().hex}'}
            state['applicationIntent'] = intent
            state['applicationOutcome'] = 'ready'
            await dispatch_application(intent)

        async def show(person_id, trigger=None):
            if state['denied'] or state['busy']:return
            state['generation'] += 1
            generation = state['generation']
            details.clear()
            try:
                response = await run.io_bound(service.head_response, identifier, person_id)
                await recheck_access(service.recheck_head_access, identifier)
                if state['denied'] or generation != state['generation']:
                    return
                with details:
                    if response is None:
                        ui.label(L('尚未提交。', 'No submission.'))
                    elif response.get('contentDisposition')=='LOGICALLY_ERASED':
                        ui.label(L('問卷原文已處置，修訂身份及最少命令證據保留。這不表示所有副本均已清除。',
                            'Questionnaire content was disposed; revision identity and minimum command proof remain. This does not mean all copies were purged.')).props('data-testid=head-response-content-disposed')
                        if not response.get('historical'):
                            ui.label(_application_text(response.get('application')))
                    else:
                        from nicegui_app.ui.i18n import day_label
                        ui.label(f"{response['displayName']} · {response['className']}").classes('font-semibold')
                        days = L('暫無可當值日', 'No available weekdays') if response['answerKind'] == 'none_available' else (
                            ' · '.join(day_label(day) for day in response['weekdays']))
                        first = '—' if response['firstEver'] is None else (
                            L('是', 'Yes') if response['firstEver'] else L('否', 'No'))
                        with ui.element('dl').classes('registration-answer'):
                            for label, value in ((L('可當值日', 'Available days'), days),
                                                 (L('首次擔任', 'First year'), first)):
                                with ui.element('dt'):
                                    ui.label(label)
                                with ui.element('dd'):
                                    ui.label(value)
                            if response['explanation']:
                                with ui.element('dt'):
                                    ui.label(L('原因', 'Reason'))
                                with ui.element('dd'):
                                    ui.label(response['explanation']).props('data-testid=head-response-explanation')
                            with ui.element('dt'):
                                ui.label(L('提交時間', 'Submitted'))
                            with ui.element('dd'):
                                ui.label(history_time_text(response['receivedAt']))
                        historical = response.get('historical')
                        ui.label(L('過往回覆，僅供查閱。', 'Past response · Read only') if historical
                                 else _application_text(response.get('application'))).props('data-testid=head-response-application')
                        if not historical and (response.get('application') or {}).get('status') == 'pending':
                            ui.button(L('重新核對可當值日', 'Review pending availability'),
                                on_click=lambda: review_application(person_id,
                                    f"{response['displayName']} · {response['className']}")).props('outline data-testid=head-application-review')
                    def close_response():
                        details.clear()
                        if trigger is not None and not trigger.is_deleted:
                            ui.run_javascript(f'document.getElementById("c{trigger.id}")?.focus()')

                    ui.button(L('收起回覆', 'Close response'), on_click=close_response).props(
                        'flat data-testid=head-close-response')
                details.run_method('focus')
            except PermissionError:
                invalidate()
            except Exception:
                if not state['denied'] and generation == state['generation']:
                    status.set_text(L('未能核對回覆，請重試。', 'Could not verify the response. Please retry.'))

        def render(data):
            if state['denied']:return
            state['context'] = data['collection']
            state['contextFresh'] = True
            state['page'] = data['page']
            counts = [L(f"已交 {data['receivedCount']} / {data['expectedCount']} 人",
                        f"{data['receivedCount']} of {data['expectedCount']} received"),
                      L(f"待跟進 {data['followupCount']} 人", f"{data['followupCount']} to follow up")]
            if data['applicationPendingCount']:
                counts.append(L(f"待套用 {data['applicationPendingCount']} 人", f"{data['applicationPendingCount']} pending"))
            if data['historicalCount']:
                counts.append(L(f"過往回覆 {data['historicalCount']} 人", '1 past response' if data['historicalCount'] == 1 else f"{data['historicalCount']} past responses"))
            if search.value or followup.value:
                counts.append(L(f"符合條件 {data['total']} 人", '1 match' if data['total'] == 1 else f"{data['total']} matches"))
            summary.clear()
            with summary:
                for item in counts:
                    ui.label(item)
                if data['expectedCount']:
                    ui.element('progress').props(
                        f'aria-hidden=true max="{data["expectedCount"]}" value="{data["receivedCount"]}"')
            toggle.set_text(L('暫停收集', 'Close collection') if data['collection']['isOpen'] else L('開放收集', 'Open collection'))
            rows.clear()
            with rows:
                if data['items']:
                    with ui.element('table').classes('registration-members').props('data-testid=registration-members'):
                        with ui.element('thead'), ui.element('tr'):
                            for title in (L('姓名／班別', 'Name / class'), L('問卷', 'Response'),
                                          L('帳戶', 'Account'), L('隊員分類', 'Classification')):
                                with ui.element('th').props('scope=col'):
                                    ui.label(title)
                        with ui.element('tbody'):
                            for item in data['items']:
                                _progress_row(item, show)
                else:
                    ui.label(L('找不到符合條件的風紀。', 'No matching prefects.') if search.value or followup.value
                             else L('請先匯入風紀名單。', 'Import your prefect list to get started.'))
            pager.clear()
            with pager:
                _pager(data, lambda page: refresh(page=page), prefix='head-collection-progress', alive=lambda: not state['denied'])

        async def refresh(delta=0, *, preserve_result=False, page=None):
            if state['busy'] or state['denied']:
                return
            state['page'] = page if page is not None else max(1, state['page'] + delta)
            state['generation'] += 1
            generation = state['generation']
            query, followup_only = search.value or '', followup.value
            details.clear()
            try:
                result = await run.io_bound(service.expected, identifier, page=state['page'], query=query,
                    followup_only=followup_only)
                await recheck_access(service.recheck_head_access, identifier)
                if not state['denied'] and generation == state['generation']:
                    render(result)
                    return True
            except PermissionError:
                invalidate()
            except Exception:
                if not preserve_result and not state['denied'] and generation == state['generation']:
                    status.set_text(L('未能更新進度，請重試。', 'Could not refresh progress. Please retry.'))
            return False

        def render_change_recovery():
            change_recovery.clear()
            outcome = state['changeOutcome']
            if state['denied'] or outcome not in ('unknown', 'committed') or state['changeIntent'] is None:
                return
            intent = state['changeIntent']
            with change_recovery:
                if outcome == 'unknown':
                    ui.label(L('重試會沿用原先選擇的收集狀態。若變更已完成，系統會取回原收據；否則會嘗試完成變更。',
                        'Retry uses the same requested state. If the change was saved, it retrieves the receipt; otherwise it tries to finish saving.'))
                    ui.label(L('請留在本頁，以便重試剛才的操作。', 'Stay on this page to retry the original operation.'))
                    action = L('開放收集', 'Open collection') if intent.is_open else L('暫停收集', 'Close collection')
                    ui.label(L(f'原操作 · {action}', f'Original action · {action}'))
                    ui.button(L('重試原狀態指令', 'Retry original state change'),
                        on_click=lambda: dispatch_change(intent)).props('outline data-testid=head-change-retry')
                reference_details((L('操作參考編號', 'Command reference'), intent.command_id),
                                  (L('操作前的問卷版本', 'Collection version before the change'), f'v{intent.expected_version}'))

        async def dispatch_change(intent):
            if (state['busy'] or state['denied'] or state['changeIntent'] is not intent
                    or state['changeOutcome'] not in ('ready', 'unknown')):
                return
            state.update(busy=True, changeOutcome='submitting')
            change_recovery.clear()
            status.set_text(L('正在更新問卷收集狀態…', 'Saving the collection state; wait for the result.'))
            toggle.disable()
            try:
                receipt = await run.io_bound(service.set_collection_open, intent.identifier,
                    expected_version=intent.expected_version, is_open=intent.is_open, command_id=intent.command_id)
                result = {'outcome': 'committed', 'receipt': receipt}
            except Exception as error:
                result = command_error(error)
            finally:
                state['busy'] = False
                if not state['denied']:
                    toggle.enable()
            if state['denied'] or state['changeIntent'] is not intent:
                return
            result = _collection_result(intent, result)
            state['changeOutcome'] = result['outcome']
            if result['outcome'] == 'denied':
                invalidate()
                status.set_text(L('權限已失效；這不表示原狀態變更已取消。',
                    'Access is no longer valid; this does not cancel the original state change.'))
                return
            if result['outcome'] == 'committed':
                receipt = result['receipt']
                message = (L('已儲存上次更改的問卷收集狀態。', 'The original collection state change was saved.') + ' ' +
                    _collection_backup_text(receipt))
                status.set_text(message)
                # A replayed receipt is historical evidence, not the current
                # collection. Only an ordinary authorized read updates context.
                state['contextFresh'] = False
                refreshed = await refresh(preserve_result=True)
                if not refreshed and not state['denied']:
                    status.set_text(message + ' ' + L('目前狀態未能核對；更改前請先重新核對。',
                        'Current state could not be checked; refresh before another change.'))
            elif result['outcome'] in ('not_committed', 'invalid'):
                state['contextFresh'] = False
                status.set_text(L('此次狀態變更未提交。請重新核對目前版本，再決定下一步。',
                    'This state change was not committed. Refresh the current version before proceeding.'))
            else:
                state['changeOutcome'] = 'unknown'
                status.set_text(L('原狀態變更結果未確認；請明確重試原指令，不要另建指令。',
                    'The original state change outcome is unknown; explicitly retry that command before creating another.'))
            render_change_recovery()

        async def change_open():
            if state['busy'] or state['denied'] or state['changeDialog'] is not None:
                return
            if state['changeOutcome'] == 'unknown':
                render_change_recovery()
                return
            if not state['contextFresh']:
                status.set_text(L('更改前請先重新核對目前版本。', 'Refresh the current version before another change.'))
                return
            context = state['context']
            generation = state['generation']
            with ui.dialog().props('role=alertdialog').on('keydown', js_handler=_DIALOG_TAB_CYCLE) as dialog, ui.card():
                state['changeDialog'] = dialog
                title = ui.label(L('確認暫停收集', 'Confirm closing the collection') if context['isOpen']
                    else L('確認開放收集', 'Confirm opening the collection')).classes('font-semibold')
                description = ui.label(L('暫停收集會停止新提交及修改，回覆仍保留。',
                    'Closing pauses new submissions and corrections, retaining responses.') if context['isOpen']
                    else L('開放後，成員可提交及修改此學年問卷；現有回覆仍保留。',
                        'Opening allows members to submit and correct this academic-year questionnaire; existing responses are retained.'))
                dialog.props(f'aria-labelledby={title.html_id} aria-describedby={description.html_id}')
                ui.button(L('取消', 'Cancel'), on_click=lambda: dialog.submit(False)).props('outline')
                ui.button(L('暫停收集', 'Close collection') if context['isOpen'] else L('開放收集', 'Open collection'),
                    on_click=lambda: dialog.submit(True)).props('data-testid=head-collection-confirm')
            dialog.on('hide', lambda: dialog.delete() if not dialog.is_deleted else None)
            try:
                confirmed = await dialog
            finally:
                if state['changeDialog'] is dialog:
                    state['changeDialog'] = None
                if not dialog.is_deleted:
                    dialog.close()
            if confirmed is not True or state['denied'] or generation != state['generation']:
                return
            intent = _CollectionIntent(context['yearStart'], f'collection-state:{uuid4().hex}',
                identifier, context['version'], not context['isOpen'])
            state.update(changeIntent=intent, changeOutcome='ready')
            await dispatch_change(intent)

        with tools:
            clear_registration = registration_panel(main, service, identifier, progress=progress, switches=switches, refresh=refresh,
                invalidate=invalidate, locked=lambda: state['denied'] or state['busy'] or
                state['changeOutcome'] == 'unknown' or state['applicationOutcome'] == 'unknown')
        with switches:
            toggle = ui.button('', on_click=change_open).props('outline data-testid=head-collection-toggle')
            ui.link(L('成員填寫連結', 'Form link'), INDEX + '/' + identifier).props('data-testid=head-member-form-link')
            copy_label = L('複製問卷連結', 'Copy form link')
            copy_link = ui.button(icon='content_copy').props(
                f'flat round aria-label="{attr(copy_label)}" data-testid=head-copy-form-link')
            copy_link.tooltip(copy_label)

            def copied(event):
                if event.args is True:
                    ui.notify(L('已複製問卷連結', 'Form link copied'), position='top', timeout=2000)
                else:
                    ui.notify(L('請長按或右擊「成員填寫連結」，選擇複製連結。',
                                'Press and hold or right-click “Form link” to copy it.'), timeout=5000)

            copy_link.on('click', copied, js_handler='''async () => {
                const link = document.querySelector('[data-testid="head-member-form-link"]')
                try {
                    await navigator.clipboard.writeText(link.href)
                    emit(true)
                } catch {
                    emit(false)
                }
            }''')
        async def change_followup():
            clear_suggestions()
            state['page'] = 1
            await refresh()
        with filters:
            prompt = L('搜尋姓名或班別', 'Search name or class')
            search = ui.input(placeholder=L('搜尋姓名或班別', 'Name or class')).props(
                f'dense outlined aria-label="{attr(prompt)}" maxlength=100 data-testid=head-collection-search').classes('grow min-w-0')
            clear_suggestions = attach_suggestions(search,
                lambda term, followup_only: [item['displayName'] for item in service.expected(
                    identifier, query=term, followup_only=followup_only)['items']],
                submit=lambda: refresh(page=1), active=lambda: not main.is_deleted and not state['denied'] and not state['busy'],
                recheck=lambda: recheck_access(service.recheck_head_access, identifier), on_denied=invalidate,
                scope=lambda: followup.value)
            ui.button(L('搜尋／核對', 'Search / refresh'), on_click=lambda: refresh(page=1)).props('outline data-testid=head-collection-search-submit')
            followup = ui.checkbox(L('只顯示待跟進', 'Follow-up only'), value=False,
                                   on_change=change_followup).props('data-testid=head-followup-only')
        render(initial)
