"""Restricted persistent inbox with explicit, versioned personal state changes."""
from roster_core.command_backup_policy import receipt_backup_valid
from copy import deepcopy
from uuid import UUID, uuid4
from datetime import datetime
import json
from pathlib import Path
from urllib.parse import urlencode
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.inbox_navigation import InboxOrigin, inbox_focus, inbox_task_allowed
from nicegui_app.ui.inbox_preferences import edit_inbox_preferences, load_inbox_preferences
from nicegui_app.ui.trial_navigation import guarded_navigation_link
from nicegui import run, ui
from nicegui.elements.mixins.text_element import TextElement
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.workflow_navigation import render_page_shortcuts
from nicegui_app.ui.person_notice import presentation
from .member_exchanges import status_label
from .member_reciprocal import obligation_status
from nicegui_app.ui.date_display import date_selection_text, weekday_text
from nicegui_app.ui.business_labels import business_label
from .member_availability import _pager, _history_time


def _read_receipt_matches(result, attempt):
    """The existing inbox command returns every exact selected notice, not consent."""
    if not (type(result) is dict and result.get('commandId') == attempt['kwargs']['command_id']
            and receipt_backup_valid(result)
            and type(result.get('replayed')) is bool and type(result.get('markedRead')) is int
            and type(result.get('notifications')) is list):
        return False
    selected = {(item.get('scope', 'exchange'), item['requestId'], item['version']) for item in attempt['args'][0]}
    if not 1 <= len(selected) <= 20 or not 0 <= result['markedRead'] <= len(selected):
        return False
    actual = []
    for item in result['notifications']:
        if (type(item) is not dict or set(item) != {'scope', 'requestId', 'version', 'readAt'}
                or type(item['scope']) is not str or type(item['requestId']) is not str
                or type(item['version']) is not int or type(item['readAt']) is not str):
            return False
        try:
            parsed = datetime.strptime(item['readAt'], '%Y-%m-%dT%H:%M:%SZ')
            if parsed.strftime('%Y-%m-%dT%H:%M:%SZ') != item['readAt']:
                return False
        except ValueError:
            return False
        actual.append((item['scope'], item['requestId'], item['version']))
    return len(actual) == len(selected) and set(actual) == selected


def _notification_state(item):
    """Detach the exact displayed identity and state; never infer actionability."""
    fields = {'scope', 'requestId', 'version', 'stateVersion', 'readAt', 'archivedAt'}
    if (type(item) is not dict or not fields <= set(item)
            or item['scope'] not in {'exchange', 'reciprocal', 'person'}
            or type(item['requestId']) is not str
            or type(item['version']) is not int or not 1 <= item['version'] <= 2**63 - 1
            or type(item['stateVersion']) is not int or not 0 <= item['stateVersion'] <= 2**63 - 1):
        raise ValueError('Capture a complete displayed notification state.')
    if item['scope'] == 'person':
        if (item['version'] != 1 or len(item['requestId']) != 64
                or any(character not in '0123456789abcdef' for character in item['requestId'])):
            raise ValueError('Capture the exact person notification.')
    elif str(UUID(item['requestId'])) != item['requestId']:
        raise ValueError('Capture the canonical request identity.')
    for name in ('readAt', 'archivedAt'):
        value = item[name]
        if value is not None:
            if type(value) is not str:
                raise ValueError('Capture a canonical notification timestamp.')
            parsed = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')
            if parsed.strftime('%Y-%m-%dT%H:%M:%SZ') != value:
                raise ValueError('Capture a canonical notification timestamp.')
    if item['stateVersion'] == 0 and (item['readAt'] is not None or item['archivedAt'] is not None):
        raise ValueError('Initial notification state cannot contain a saved timestamp.')
    return {name: deepcopy(item[name]) for name in fields}


def _state_receipt_matches(result, attempt):
    """Reconcile the exact captured state effect before any refresh or focus."""
    try:
        action = attempt['kwargs']['action']
        operation = 'member_notifications_read' if action == 'read' else 'member_notifications_state_changed'
        if (action not in {'read', 'unread', 'archive', 'restore'} or type(result) is not dict
                or result.get('commandId') != attempt['kwargs']['command_id']
                or result.get('operation') != operation or result.get('action') != action
                or not receipt_backup_valid(result) or type(result.get('replayed')) is not bool
                or type(result.get('changed')) is not int or type(result.get('notifications')) is not list):
            return False
        if action == 'read':
            if type(result.get('markedRead')) is not int or result['markedRead'] != result['changed']:
                return False
        elif 'markedRead' in result:
            return False
        selected = attempt['args'][0]
        captured = attempt['expected']['notifications']
        if type(selected) not in (tuple, list) or type(captured) not in (tuple, list) or not 1 <= len(selected) == len(captured) <= 20:
            return False
        expected = {}
        for key, source in zip(selected, captured):
            state = _notification_state(source)
            if set(source) != set(state) or type(key) is not dict or set(key) != {'scope', 'requestId', 'version', 'stateVersion'}:
                return False
            if key != {name: state[name] for name in key}:
                return False
            identity = state['scope'], state['requestId'], state['version']
            if identity in expected:
                return False
            expected[identity] = state
        field = 'readAt' if action in {'read', 'unread'} else 'archivedAt'
        other = 'archivedAt' if field == 'readAt' else 'readAt'
        set_timestamp = action in {'read', 'archive'}
        changed = 0
        seen = set()
        for item in result['notifications']:
            state = _notification_state(item)
            if set(item) != set(state):
                return False
            identity = state['scope'], state['requestId'], state['version']
            if identity in seen or identity not in expected:
                return False
            seen.add(identity)
            prior = expected[identity]
            differs = (prior[field] is None) if set_timestamp else (prior[field] is not None)
            if state['stateVersion'] != prior['stateVersion'] + int(differs) or state[other] != prior[other]:
                return False
            if (not differs and state[field] != prior[field]
                    or differs and set_timestamp and state[field] is None
                    or differs and not set_timestamp and state[field] is not None):
                return False
            changed += int(differs)
        return seen == set(expected) and result['changed'] == changed
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False


def _notification_empty_text(view):
    """Describe only the successfully loaded view, never all personal history."""
    return L(*{
        'unread': ('目前沒有未讀通知。', 'No unread notifications.'),
        'all': ('目前沒有未封存通知。', 'No unarchived notifications.'),
        'needs_action': ('目前沒有需要你處理的通知。', 'No notifications currently require your action.'),
        'archived': ('目前沒有已封存通知。', 'No archived notifications.'),
    }[view])


def _notification_empty_next(view):
    """Next step for a successfully loaded filter; never a read-failure fallback."""
    return L(*{
        'unread': ('可切換「收件匣」查看已讀通知，或到「我的當值」核對安排。', 'Switch to Inbox for read notices, or check My duties for your assignments.'),
        'all': ('可切換「已封存」查閱舊通知，或到「我的當值」查看現行安排。', 'Check Archived for older notices, or My duties for current assignments.'),
        'needs_action': ('可到「我的當值」核對現行安排。', 'Check My duties for your current assignments.'),
        'archived': ('可切換「收件匣」查看未封存通知；封存不代表完成工作。', 'Switch to Inbox to check unarchived notifications. Archiving does not complete a task.'),
    }[view])


def notification_presentation(item):
    """Keep role labels and the private inbox aligned in practice and normal use."""
    if item['scope'] == 'person':
        if change := item.get('availabilityChange'):
            if change.get('publishedDutyAffected'):
                return L('請核對已發布的當值', 'Check your published duty'), '/members'
            if change.get('activity'):
                return L('學校活動時段已更新', 'School activity updated'), '/members/availability'
            return L('可當值日已更新', 'Availability updated'), '/members/availability'
        return presentation(item['kind'])
    if item['scope'] == 'reciprocal':
        return obligation_status(item['kind']), None
    # Keep the event in its original place. Only an authorised, newer status can retire a prompt.
    if item.get('actionStatus') and item['actionStatus'] != item['kind']:
        if item['kind'] == 'WAITING_RECIPIENT':
            return L(*{
                'DIRECT': ('互調邀請已發出', 'Exchange invitation sent'),
                'ONE_WAY_COVER': ('代崗邀請已發出', 'Cover invitation sent'),
                'RECIPROCAL_COVER': ('代崗及補當值邀請已發出', 'Cover and return invitation sent'),
                'RECIPROCAL_RETURN': ('已提出補當值安排', 'Return duty proposed'),
                'DRAFT_RECIPROCAL_RETURN': ('已在草稿提出補當值安排', 'Return duty proposed in a draft'),
                'RECIPROCAL_RECONFIRM': ('已要求重新確認補當值', 'Reconfirmation requested for a return duty'),
                'RECIPROCAL_WAIVER': ('已申請豁免補當值', 'Waiver requested for a return duty'),
                'REVERSAL': ('已提出恢復原有安排', 'Restoration of original duties proposed'),
            }.get(item.get('proposalKind'), ('調更邀請已發出', 'Duty change invitation sent'))), None
        if item['kind'] == 'WAITING_HEAD':
            return L('雙方已同意並交由 Head 審核', 'Both agreed and the request went to Head for review'), None
        if item['kind'] == 'AWAITING_PUBLICATION':
            return L('調更安排已獲同意', 'Duty change agreed'), None
    return status_label(item['kind'], item['proposalKind'], awaiting_your_reply=item['needsAction']
                        and item.get('needsActionReason') == 'exchange_response_required'), None


def _duty_place(duty):
    post = business_label(duty['post'], duty.get('postLabel'), duty.get('postLabelZh'))
    return ' · '.join(part for part in (post, duty['room']) if part)


def _publication_summary(current, notice_version):
    dates = current['dates']
    count = len(current['duties'])
    single = current['status'] == 'assigned' and count == 1 and current['version'] == notice_version
    period = date_selection_text(dates, include_weekdays=not single or len(dates) == 1)
    if current['status'] != 'assigned':
        return period, L(*{
            'empty': ('已核對，此更表目前沒有你的當值。', 'Checked: you have no current assignments on this roster.'),
            'withdrawn': ('此更表已撤回。', 'This roster has been withdrawn.'),
            'unavailable': ('未能查閱此更表。', 'This roster is unavailable to you.'),
        }[current['status']])

    if not single:
        return period, L(f'你有 {count} 項當值。', 'You have one duty.' if count == 1 else f'You have {count} duties.')
    duty = current['duties'][0]
    when = f"{duty['serviceStart']}–{duty['serviceEnd']}"
    if len(dates) > 1:
        # Keep gaps in the roster dates. The weekday below refers only to this person's duty.
        day = datetime.fromisoformat(duty['date']).date()
        when = f'{weekday_text(day)} {day.day}/{day.month} · {when}'
    return period, f'{when}\n{_duty_place(duty)}'


def _action_label(item):
    reason = item["needsActionReason"]
    if reason == "exchange_response_required":
        return L(*{
            "DIRECT": ("回覆互調邀請", "Respond to the exchange"),
            "ONE_WAY_COVER": ("回覆單向代崗", "Respond to one-way cover"),
            "RECIPROCAL_COVER": ("回覆代崗與補當值條件", "Respond to cover and return terms"),
            "RECIPROCAL_RETURN": ("回覆補當值安排", "Respond to proposed return cover"),
            "DRAFT_RECIPROCAL_RETURN": ("回覆草稿中的補當值安排", "Respond to draft return cover"),
            "RECIPROCAL_RECONFIRM": ("回覆現有補當值安排", "Respond to the existing return duty"),
            "RECIPROCAL_WAIVER": ("回覆豁免補當值的提案", "Respond to the waiver proposal"),
            "REVERSAL": ("回覆恢復安排提案", "Respond to the restoration proposal"),
        }.get(item.get("actionProposalKind"), ("回覆申請", "Respond to the request")))
    return L(*{
        "exchange_head_review_required": ("審核調更申請", "Review the duty change request"),
        "exchange_application_required": ("查看可生效的調更安排", "View the duty change ready to apply"),
        "exchange_review_needed_deadline": ("核對最新狀態及期限", "Check current status and cutoff"),
        "exchange_review_needed_context": ("重新核對申請及當值", "Review the request and current duties"),
        "reciprocal_reconfirmation_required": ("重新核對補當值安排", "Review the existing return cover"),
        "reciprocal_return_proposal_required": ("選一更讓對方接替", "Choose a published duty to propose for return"),
        "availability_head_review_required": ("審核可當值日申請", "Review the availability request"),
        "exchange_review_needed": ("查看調更申請的最新狀態", "Check the current duty change status"),
        "reciprocal_review_needed_context": ("查看最新的補當值安排", "Check the current return duty"),
    }.get(reason, ("開啟這項待辦", "Open this task")))


@ui.page('/members/notifications')
async def notifications():
    from nicegui_app.ui.trial_navigation import register_page_leave_guard
    # Filters are view state; in-flight/unknown commands remain InboxMutation-owned.
    register_page_leave_guard(lambda: True)
    with surface(L('我的通知', 'My notifications')) as protected:
        client = ui.context.client
        trial = bool(getattr(protected, '_trial_navigation_enabled', False))
        preference_key, preferences = await load_inbox_preferences()
        params = client.request.query_params if client.request else {}
        origin = InboxOrigin.from_inbox(params if any(key in params for key in ('view', 'page', 'order', 'focus')) else
                                        {'view': preferences.view})
        initial_view, initial_page, initial_order = origin.view, origin.page, origin.order
        return_focus = origin.focus
        refresh_page = initial_page
        from nicegui_app.ui.member_workbench import member_chrome
        if trial:
            ui.add_css(Path(__file__).parents[1].joinpath('member_workbench.css').read_text(encoding='utf8'))
            protected.classes('member-workbench', remove='max-w-3xl')
        else:
            member_chrome(protected)
        ui.label(L('我的通知', 'My notifications')).classes('text-2xl font-semibold').props('role=heading aria-level=1')
        from nicegui_app.ui.member_surface import has_study_work_access
        from nicegui_app.ui.trial_navigation import navigation_context
        shortcuts = [] if trial else [(L('返回我的當值', 'Back to my duties'), '/members')]
        if has_study_work_access(navigation_context()):
            shortcuts.append((L('查看隊伍待審批調更', 'View team exchanges awaiting review'),
                              '/members/head/exchanges?view=review'))
        if shortcuts:
            render_page_shortcuts(shortcuts, label=L('通知相關入口', 'Notification shortcuts'))
        receipt = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=notification-receipt')
        generation = 0
        displayed = None
        marking = False
        action_controls = []

        def terminal():
            nonlocal generation
            generation += 1
            action_controls.clear()

        descriptions = {
            'read': ('已標為已讀。申請及當值維持原狀。', 'Read state saved. Requests and duties are unchanged.'),
            'unread': ('已標為未讀。申請及當值維持原狀。', 'Marked as unread. Requests and duties are unchanged.'),
            'archive': ('通知已封存。未完成的工作仍在「待處理」', 'Notification archived. Unfinished tasks stay in Needs action'),
            'restore': ('通知已還原，已讀狀態維持不變。', 'Notification restored. Read status is unchanged.'),
        }
        class InboxMutation(MemberMutation):
            async def retry_original(self):
                try:
                    await super().retry_original()
                finally:
                    sync_controls()

        mutation = InboxMutation(protected, receipt, describe=lambda value: L(*descriptions[value['action']]),
            test_id='notification', validator=_state_receipt_matches, on_terminal=terminal, concise=True)
        view_labels = {'unread': L('未讀', 'Unread'), 'all': L('收件匣', 'Inbox'),
                       'needs_action': L('待處理', 'Needs action'), 'archived': L('已封存', 'Archived')}
        with ui.element('div').classes('member-notification-toolbar') as toolbar:
            filter_control = ui.toggle(view_labels, value=initial_view)\
                .classes('member-view-switch').props('unelevated no-caps role=group data-testid=notification-filter '
                    'aria-label="' + L('通知檢視', 'Notification view') + '"')
            order_control = ui.toggle({'latest': L('最新通知', 'Newest first'), 'deadline': L('最早截止', 'Earliest deadline')},
                                      value=initial_order).classes('member-view-switch').props(
                'unelevated no-caps role=group aria-label="' + L('待處理排序', 'Task order') + '"')
            order_control.set_visibility(initial_view == 'needs_action')
        with ui.column().classes('w-full member-inbox-results'):
            reminders = ui.column().classes('w-full gap-1 border-b pb-3').props('data-testid=notification-duty-reminders')
            reminders.set_visibility(False)
            with ui.element('div').classes('member-inbox-count'):
                summary = ui.label().props('tabindex=-1 data-testid=notification-summary')
                page_actions = ui.element('div')
            read_status = ui.label().classes('member-read-status').props('role=status aria-live=polite')
            body = ui.column().classes('w-full member-notification-list')

        explanation = ui.expansion(L('已讀、封存與待處理有甚麼分別？', 'What do Read, Archived and Needs action mean?'))
        with explanation.classes('member-notification-explanation'):
            ui.label(L('已讀和封存只改變通知清單。要回覆申請或查看最新安排，請開啟相應通知內的連結。',
                'Marking a notice read or archiving it only changes the inbox. Use the link in the notice to reply or check the latest arrangements.'))
            ui.label(L('封存後，通知的已讀狀態會保留，未完成的工作仍可在「待處理」找到。',
                'Archiving keeps the notice’s read status. Unfinished tasks stay in Needs action.'))

        def sync_controls():
            if not mutation.alive():
                return
            locked = marking or mutation.busy or mutation.unresolved()
            for control in (filter_control, order_control, refresh):
                if not control.is_deleted:
                    control.set_enabled(not locked)
            for control, eligible, turn in action_controls:
                if not control.is_deleted:
                    control.set_enabled(eligible and turn == generation and not marking and not mutation.blocked())

        async def change(selected, action, turn, page, portal):
            nonlocal marking, generation
            if marking or mutation.blocked() or turn != generation or not selected:
                return
            captured = tuple(_notification_state(item) for item in selected)
            keys = [{name: item[name] for name in ('scope', 'requestId', 'version', 'stateVersion')} for item in captured]
            command = 'notification-state:' + uuid4().hex
            marking = True
            generation += 1  # An older read cannot release this captured command.
            sync_controls()
            try:
                async def presented(_result):
                    await load(page)
                    if mutation.alive():
                        await client.run_javascript("document.querySelector('[data-testid=notification-receipt]')?.focus({preventScroll:true})")
                await mutation.submit(portal.change_notification_state, (keys,), dict(action=action, command_id=command),
                    expected=dict(notifications=captured), after=presented, result_path=None)
            finally:
                marking = False
                sync_controls()

        def item_action(item, action, turn, page, portal):
            captured = deepcopy(item)
            async def perform():
                await change((captured,), action, turn, page, portal)
            return perform

        def selected_view():
            view = filter_control.value
            return view, order_control.value if view == 'needs_action' else 'latest'

        async def load(page=1):
            nonlocal return_focus, generation, refresh_page, displayed
            if not mutation.alive() or mutation.unresolved():
                return
            refresh_page = page
            generation += 1
            turn = generation
            view, order = selected_view()
            order_control.set_visibility(view == 'needs_action')
            same_view = displayed is not None and displayed[:2] == (view, order)
            # Preserve the last list only for the same filter/order, never an
            # old empty placeholder while a fresh result is still unknown.
            showing_previous = same_view and displayed[3]
            body.set_visibility(showing_previous)
            page_actions.set_visibility(showing_previous)
            body.props('aria-busy=true')
            reminders.set_visibility(False)
            summary.set_text(displayed[2] if showing_previous else '')
            read_status.set_text(L('正在讀取通知…', 'Loading notifications…'))
            sync_controls()
            try:
                portal = get_member_portal()
                options = {'with_current_duties': True} if trial else {}
                if order == 'deadline':
                    options['order'] = order
                if not preferences.reminders:
                    options['show_duty_reminders'] = False
                data = await run.io_bound(lambda: portal.notification_page(page=page, view=view, **options))
                if (data['view'] != view or type(data['items']) is not list or len(data['items']) > 20
                        or any(type(item.get('needsAction')) is not bool for item in data['items'])):
                    raise ValueError('Inbox projection differs from the selected view.')
                states = [_notification_state(item) for item in data['items']]
                identities = [(item['scope'], item['requestId'], item['version']) for item in states]
                if len(identities) != len(set(identities)):
                    raise ValueError('Inbox projection repeats a notification.')
            except PermissionError:
                mutation.deny()
                return
            except Exception:
                if mutation.alive() and turn == generation and selected_view() == (view, order):
                    body.props('aria-busy=false')
                    read_status.set_text(L('未能更新通知。下方顯示上次的結果，可按「更新通知」重試。',
                        'Could not update notifications. The previous results are shown below. Select Refresh to try again.')
                        if showing_previous else L('未能載入這個分類的通知。請按「更新通知」重試。',
                        'Could not load this inbox view. Select Refresh to try again.'))
                return
            if (not mutation.alive() or mutation.unresolved() or turn != generation
                    or selected_view() != (view, order)):
                return
            mutation.projection_loaded()
            body.props('aria-busy=false')
            read_status.set_text('')
            due = data.get('dutyReminders', ())
            reminders.clear()
            reminders.set_visibility(bool(due) or due is None)
            with reminders:
                if due is None:
                    ui.label(L('未能核對即將開始的當值，請更新通知重試。',
                               'Could not verify upcoming duties. Refresh notifications to retry.')).props('role=status')
                elif due:
                    ui.label(L('即將開始的當值', 'Upcoming duties')).classes('font-semibold')
                    for duty in due:
                        dates = date_selection_text((duty['date'],)).splitlines()[0]
                        time_range = f"{duty['serviceStart']}–{duty['serviceEnd']}"
                        caption = ' · '.join(part for part in (dates, time_range, _duty_place(duty)) if part)
                        destination = '/members?' + urlencode({'publication': duty['scheduleId']}) if trial else '/members'
                        guarded_navigation_link(ui.link(caption, destination).classes('min-h-11 break-words').props(
                            'data-testid=notification-duty-reminder'))
            refresh_page = data['page']
            if trial or return_focus:
                location = InboxOrigin(view, order, data['page']).href()
                ui.run_javascript('history.replaceState(history.state, "", ' + json.dumps(location) + ')')
            if view == 'needs_action' and data['total']:
                summary.set_text(L(f"{data['unreadTotal']} 則未讀 · {data['total']} 項待處理",
                    f"{data['unreadTotal']} unread · {data['total']} awaiting action"))
            else:
                summary.set_text(L(f"{data['unreadTotal']} 則未讀", f"{data['unreadTotal']} unread"))
            if order == 'deadline' and data['total']:
                summary.set_text(summary.text + L(' · 未能確認截止時間的項目排在最後', ' · Items without a verified deadline appear last'))
            action_controls.clear()
            body.clear()
            page_actions.clear()
            page_actions.set_visibility(True)
            with page_actions:
                keys = tuple(item for item in states if item['readAt'] is None)
                async def mark():
                    await change(keys, 'read', turn, data['page'], portal)
                button = ui.button(L('將本頁通知標為已讀', 'Mark this page as read'), on_click=mark).classes('min-h-11')\
                    .props('flat no-caps data-testid=notification-mark-page')
                button.set_visibility(bool(keys))
                action_controls.append((button, bool(keys), turn))
            with body:
                if trial and data['publicationDuties'] is None:
                    ui.label(L('未能讀取更表的現行當值安排。', 'Current duties could not be loaded.')).props('role=status')
                    ui.button(L('重新載入更表當值', 'Reload roster duties'), on_click=lambda: load(data['page']))\
                        .props('outline data-testid=notification-publication-retry')
                for position, (item, state) in enumerate(zip(data['items'], states)):
                    with ui.column().classes('w-full gap-1 border-b py-3').props('data-testid=notification-item') as card:
                        reciprocal = item['scope'] == 'reciprocal'
                        personal = item['scope'] == 'person'
                        heading, target = notification_presentation(item)
                        with ui.row().classes('w-full items-baseline justify-between'):
                            title = ui.label(heading).classes('text-lg font-semibold').style('overflow-wrap:anywhere')
                            with ui.row().classes('items-center gap-2 text-sm'):
                                ui.label(L('未讀', 'Unread') if item['readAt'] is None else L('已讀', 'Read'))
                                if item['archivedAt'] is not None:
                                    ui.label(L('已封存', 'Archived')).props('data-testid=notification-archived')
                        card.props(f'role=group aria-labelledby={title.html_id} data-unread={str(item["readAt"] is None).lower()}')
                        if availability_change := item.get('availabilityChange'):
                            rule_name = L('常規更表', 'Regular roster') if availability_change['ruleProfile'] == 'weekly' else 'CP Test Revision'
                            if window := availability_change.get('activity'):
                                interval = f"{window['start']}–{window['end']}"
                                verb = (L('已取消活動限制', 'Activity restriction removed') if availability_change['allowed']
                                        else L('學校活動，未能當值', 'Unavailable for a school activity'))
                                change_text = f'{rule_name} · {interval} · {verb}'
                            else:
                                availability = L('可當值', 'Available') if availability_change['allowed'] else L('未能當值', 'Unavailable')
                                change_text = L(f'Head 此次設定：{rule_name} · {availability}',
                                            f'Head setting in this notice: {rule_name} · {availability}')
                            with ui.column().classes('gap-1').props('data-testid=notification-availability-setting'):
                                ui.label(change_text)
                                ui.label(date_selection_text(availability_change['dates'])).classes('whitespace-pre-line').props('data-testid=notification-availability-dates')
                                if availability_change.get('restrictionsRetained'):
                                    ui.label(L('更改時仍有時段或崗位限制。', 'Other time or duty restrictions still applied at the time.'))
                                if availability_change.get('publishedDutyAffected'):
                                    ui.label(L('這次更改沒有自動換人。請核對最新安排。', 'The change did not reassign your duty. Check the latest roster.'))
                        publication = item.get('publication')
                        if publication:
                            if trial and data['publicationDuties'] is not None:
                                current = data['publicationDuties'][publication['scheduleId']]
                                period, text = _publication_summary(current, publication['publicationVersion'])
                                if period:
                                    ui.label(period).classes('whitespace-pre-line').props('data-testid=notification-publication-period')
                                ui.label(text).classes('whitespace-pre-line').props('data-testid=notification-publication-arrangements')
                            status = L('已撤回', 'withdrawn') if publication['currentStatus'] == 'withdrawn' else L('已發布', 'published')
                            current_version = publication['currentVersion']
                            notice_version = publication['publicationVersion']
                            version_text = L(f'現行更表 v{current_version}（{status}）', f'Current roster v{current_version} ({status})')
                            if notice_version != current_version:
                                version_text = L(f'通知當時 v{notice_version}', f'Notice at v{notice_version}') + ' · ' + version_text
                            ui.label(version_text).props('data-testid=notification-publication-current').style('overflow-wrap:anywhere')
                            if message := publication.get('message'):
                                ui.label(L(message['zh-HK'], message['en'])).classes(
                                    'w-full whitespace-pre-line break-words').props('data-testid=notification-publication-message')
                        action_href = item.get('actionHref')
                        has_action_link = item['needsAction'] and (inbox_task_allowed(action_href) or action_href == '/members/head/availability')
                        if item['needsAction']:
                            with ui.row().classes('items-baseline gap-2'):
                                deadline = item.get('actionDeadline') if view == 'needs_action' else None
                                if not deadline or item['archivedAt'] is not None:
                                    ui.label(L('待處理', 'Needs action')).classes('font-semibold').props('data-testid=notification-needs-action')
                                if deadline:
                                    label = L('回覆截止', 'Reply by') if deadline['kind'] == 'reply' else L('處理截止', 'Act by')
                                    from nicegui_app.ui.member_deadline import readable_deadline
                                    local = readable_deadline(deadline['local'], english=L(False, True), zone=deadline['zone'])
                                    TextElement(tag='time', text=f"{label} · {local}").props('datetime="' + deadline['local'] + '"')
                            if has_action_link:
                                action_focus = inbox_focus(item, "action")
                                action_path = InboxOrigin(view, order, data['page'], action_focus, position).task(action_href)
                                guarded_navigation_link(ui.link(_action_label(item), action_path).classes('min-h-11 font-semibold')
                                    .props(f'data-testid=notification-open-action data-inbox-focus={action_focus} data-inbox-position={position}'))
                        if trial and publication:
                            target = '/members?' + urlencode({'publication': publication['scheduleId']})
                        detail_focus = inbox_focus(item, "detail")
                        detail_path = target if personal else ('/members/reciprocal/' if reciprocal else '/members/exchanges/') + item['requestId']
                        if not has_action_link or action_href != detail_path:
                            if inbox_task_allowed(detail_path):
                                detail_path = InboxOrigin(view, order, data['page'], detail_focus, position).task(detail_path)
                            if publication:
                                label = L('核對我的當值', 'Check my duties')
                            elif personal:
                                label = L(*{
                                    '/members': ('查看我的當值', 'View my duties'),
                                    '/members/availability': ('查看我的可當值日', 'View my availability'),
                                    '/members/head/availability': ('查看隊員可當值日', 'View team availability'),
                                    '/members/head/exchanges': ('查看調更申請', 'View exchange requests'),
                                    '/members/head/memberships': ('查看隊籍設定', 'View membership settings'),
                                    '/members/reciprocal': ('查看補當值安排', 'View return duties'),
                                    '/members/security': ('查看帳戶與登入安全', 'View account and sign-in security'),
                                }.get(target, ('查看通知相關資料', 'View details related to this notice')))
                            else:
                                label = L('查看補當值進度', 'View current return duty status') if reciprocal else L('查看申請最新狀態', 'View current request')
                            detail_link = ui.link(label,
                                detail_path).classes('min-h-11' if has_action_link else 'min-h-11 font-semibold').props(
                                    f'data-testid=notification-open-request data-inbox-focus={detail_focus}')
                            guarded_navigation_link(detail_link)
                        with ui.element('div').classes('member-notice-footer'):
                            TextElement(tag='time', text=_history_time(item['createdAt'])).props(
                                'datetime="'+item['createdAt']+'" data-testid=notification-time')
                            with ui.element('div').classes('flex flex-wrap gap-2'):
                                for action in (('read' if state['readAt'] is None else 'unread'),
                                        ('archive' if state['archivedAt'] is None else 'restore')):
                                    caption = {'read': ('標記已讀', 'Mark read'), 'unread': ('標記未讀', 'Mark unread'),
                                        'archive': ('封存', 'Archive'), 'restore': ('還原通知', 'Restore notification')}[action]
                                    control = ui.button(L(*caption), on_click=item_action(state, action, turn, data['page'], portal))\
                                        .classes('min-h-11').props(f'flat no-caps data-testid=notification-{action}')
                                    action_controls.append((control, True, turn))
                if not data['items']:
                    ui.label(_notification_empty_text(view)).props('data-testid=notification-empty')
                    ui.label(_notification_empty_next(view)).props('data-testid=notification-empty-next')
                    ui.link(L('了解通知與申請狀態', 'Understand notices and request states'), '/members/help#status').props('tabindex=0 data-testid=notification-empty-help')
                elif data['pages'] > 1 or view in ('all', 'archived'):
                    _pager(data, load, prefix='notification-list')
            displayed = view, order, summary.text, bool(states)
            body.set_visibility(True)
            sync_controls()
            focus, return_focus = return_focus, ""
            if focus and (view, order, page) == (initial_view, initial_order, initial_page):
                position = origin.position if data['page'] == page else 20
                ui.run_javascript('''((id, taskView, position) => requestAnimationFrame(() => requestAnimationFrame(() => {
                  const old = document.querySelector('[data-inbox-focus="' + id + '"]');
                  const alternate = id.endsWith('-action') ? id.replace(/-action$/, '-detail') : id.replace(/-detail$/, '-action');
                  const detail = document.querySelector('[data-inbox-focus="' + alternate + '"]');
                  const actions = taskView ? [...document.querySelectorAll('[data-inbox-position]')] : [];
                  const nearest = actions.find(action => Number(action.dataset.inboxPosition) >= (position ?? 0)) || actions.at(-1);
                  const target = old || detail || nearest || document.querySelector('[data-testid="notification-summary"]');
                  target?.focus({preventScroll: true});
                  target?.scrollIntoView({block: 'nearest'});
                })))(''' + json.dumps(focus) + ', ' + json.dumps(view == 'needs_action')
                    + ', ' + json.dumps(position) + ')')

        with toolbar:
            refresh = ui.button(L('更新通知', 'Refresh'), on_click=lambda: load(refresh_page)).props('flat no-caps data-testid=notification-refresh')
            if preference_key:
                async def choose_preferences():
                    nonlocal preferences
                    if not mutation.alive() or mutation.unresolved() or mutation.busy:
                        return
                    revised = await edit_inbox_preferences(preference_key, preferences, view_labels)
                    if revised is not None and mutation.alive():
                        reload_reminders = revised.reminders != preferences.reminders
                        preferences = revised
                        if reload_reminders:
                            await load(refresh_page)
                    if not preferences_button.is_deleted:
                        await client.run_javascript(
                            "document.querySelector('[data-testid=notification-preferences]')?.focus({preventScroll:true})")
                preferences_button = ui.button(L('通知偏好', 'Preferences'), on_click=choose_preferences).props(
                    'flat no-caps data-testid=notification-preferences')
            from nicegui_app.ui.picture_guide import picture_guide_button
            picture_guide_button("status")
        filter_control.on_value_change(lambda _: load())
        order_control.on_value_change(lambda _: load())
        await load(initial_page)
