"""Browser settings scoped to the verified inbox account."""
from dataclasses import dataclass

from nicegui import run, ui

from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.components import dialog
from nicegui_app.ui.inbox_navigation import VIEWS
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.preferences import personal_preference_key, personal_preference_store


@dataclass(frozen=True)
class InboxPreferences:
    view: str = 'unread'
    reminders: bool = True


async def _scope():
    store = personal_preference_store()
    context = await run.io_bound(get_member_portal().help_context, include_preference_scope=True)
    return store, personal_preference_key('notification-inbox', context.get('preferenceOwner'))


async def load_inbox_preferences():
    try:
        store, key = await _scope()
    except (PermissionError, RuntimeError):
        return None, InboxPreferences()
    saved = store.get(key) if key else None
    if (isinstance(saved, dict) and type(saved.get('view')) is str and saved['view'] in VIEWS
            and type(saved.get('reminders')) is bool):
        return key, InboxPreferences(saved['view'], saved['reminders'])
    return key, InboxPreferences()


async def edit_inbox_preferences(key, preferences, labels):
    with dialog(title=L('通知偏好', 'Notification preferences'),
                description=L('偏好會儲存在這個瀏覽器。', 'Preferences are saved in this browser.'),
                presentation='sheet', test_id='notification-preferences-dialog') as modal:
        view = ui.select(labels, label=L('預設分類', 'Default view'), value=preferences.view).classes('w-full').props(
            'outlined data-testid=notification-default-view')
        reminders = ui.checkbox(L('顯示即將開始的當值', 'Show upcoming duty reminders'), value=preferences.reminders).props(
            'data-testid=notification-show-reminders')
        status = ui.label().props('role=status aria-live=polite')

        async def save():
            save_button.disable()
            try:
                store, current_key = await _scope()
                if key != current_key or view.value not in VIEWS:
                    raise PermissionError('The inbox preference scope changed.')
                store[key] = {'view': view.value, 'reminders': reminders.value}
                modal.submit(InboxPreferences(view.value, reminders.value))
            except (PermissionError, RuntimeError):
                status.set_text(L('未能儲存偏好，請重新登入後再試。', 'Could not save preferences. Sign in again and retry.'))
            finally:
                if not save_button.is_deleted:
                    save_button.enable()

        save_button = ui.button(L('儲存偏好', 'Save preferences'), on_click=save).props(
            'data-testid=notification-save-preferences')
        ui.button(L('取消', 'Cancel'), on_click=lambda: modal.submit(None)).props('flat')
    try:
        return await modal
    finally:
        if not modal.is_deleted:
            modal.delete()
