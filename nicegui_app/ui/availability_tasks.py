"""Three existing Head availability views; navigation never owns a command."""
import json
from nicegui import ui

from nicegui_app.ui.member_surface import L
from nicegui_app.ui.trial_navigation import confirm_page_discard, navigate_with_page_guard, register_page_leave_guard


def render_head_availability_tasks(root, current, *, blocked, initial_year=None):
    tasks = (
        ('requests', L('申請審核', 'Request reviews'), '/members/head/availability'),
        ('collections', L('問卷進度', 'Questionnaire progress'), '/members/head/availability-collections'),
        ('people', L('人員可當值日', "People's availability"), '/members/head/availability/manage'),
    )
    titles = {key: title for key, title, _ in tasks}
    if current not in titles:
        raise ValueError('Use an existing availability view.')
    title = L('可當值日管理', 'Availability management') if current == 'requests' else titles[current]
    ui.label(title).classes('text-2xl font-semibold').props(
        'role=heading aria-level=1 data-testid=availability-hub-heading')
    description = {
        'requests': L('審核請假及可當值日變更。', 'Review time off and changes to availability.'),
        'collections': L('追蹤問卷收集及待套用回覆。', 'Track questionnaire collection and pending applications.'),
        'people': L('查看每週可當值日，或一次過為多位成員設定指定日期。', 'Review weekly availability or set dates for several members.'),
    }
    ui.label(description[current]).classes('text-sm text-[var(--sy-muted)]')
    status = ui.label().props('role=status aria-live=polite data-testid=availability-task-status')
    client, opening = ui.context.client, False

    async def confirm_leave():
        nonlocal opening
        if opening or root.is_deleted:
            return False
        def cannot_leave():
            if root.is_deleted or status.is_deleted:
                return True
            if blocked():
                status.set_text(L('原操作仍在處理或結果未明；請先在本頁核對原結果。',
                    'An original operation is in flight or unresolved. Reconcile its result on this page first.'))
                return True
            return False
        if cannot_leave():
            return False
        opening = True
        try:
            flags = await client.run_javascript(_navigation_flags(current, initial_year))
            if cannot_leave():
                return False
            if type(flags) is not dict or flags.get('composing'):
                status.set_text(L('請先完成文字輸入，再切換工作。', 'Finish text composition before switching tasks.'))
                return False
            if flags.get('dirty'):
                accepted = await confirm_page_discard(L(
                    '此頁有尚未提交的輸入。放棄這些輸入並切換工作？已儲存資料不受影響。',
                    'Discard this page’s unsubmitted inputs and switch tasks? Saved data is unchanged.'))
                if accepted is not True or cannot_leave():
                    return False
            return not cannot_leave()
        except (RuntimeError, TimeoutError):
            if not root.is_deleted:
                status.set_text(L('未能核對頁面狀態；原輸入保留，請稍後再試。',
                    'Page state could not be checked. Inputs are retained; try again later.'))
            return False
        finally:
            opening = False

    register_page_leave_guard(confirm_leave)

    async def go(route):
        await navigate_with_page_guard(route)

    with ui.element('nav').classes('sy-task-navigation w-full').props(
            'aria-label="' + L('可當值日工作', 'Availability tasks') + '" data-testid=availability-task-navigation'):
        for key, title, route in tasks:
            button = ui.button(title, on_click=None if key == current else
                lambda _event, destination=route: go(destination)).classes('sy-task-navigation-button').props(
                    f'flat no-caps data-availability-task={key} data-testid=' +
                    ('head-collections' if key == 'collections' else f'availability-task-{key}'))
            if key == current:
                button.props('aria-current=page').classes('is-current')


def _navigation_flags(current, initial_year):
    # Read native fields at the navigation boundary, including an input event
    # that has not yet reached the server. Search filters are not draft data.
    if current == 'requests':
        dirty = """(() => {
          const panel=document.querySelector('[data-testid=head-availability-panel]');
          if(!panel)return false;
          return [...panel.querySelectorAll('input:not([type=hidden]),textarea')].some(input =>
            ['checkbox','radio'].includes(input.type)?input.checked:!!input.value)
            || !!panel.querySelector('[role=radio][aria-checked=true],[role=checkbox][aria-checked=true]');
        })()"""
    elif current == 'collections':
        dirty = """(() => {const root=document.querySelector('[data-testid=collection-year]');
          const input=root?.matches('input')?root:root?.querySelector('input');
          return !!input && input.value!==String(""" + json.dumps(initial_year) + ");})()"
    else:
        dirty = 'false'
    return """(() => {const composing=document.body.dataset.syFormComposing==='true'
      || !!document.querySelector('[data-setting-composing=true]');
      return {composing,dirty:""" + dirty + "};})()"
