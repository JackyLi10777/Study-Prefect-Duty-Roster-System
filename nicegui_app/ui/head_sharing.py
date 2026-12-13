"""One saved revision, a private preview and a deliberate device handoff."""
from nicegui import run
from nicegui.element import Element

from nicegui_app.services.head_roster_exports import HeadRosterExportOptions, capture, prepare_group_image, share_document
from nicegui_app.services.roster_export_session import NATIVE_SHARE_LEASE_SECONDS
from nicegui_app.services.roster_presentation import RosterCellState
from nicegui_app.ui.components import action, native_dialog
from nicegui_app.ui.date_display import date_selection_text
from nicegui_app.ui.head_exports import _bind_export_cleanup
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.native_file_share import MAX_NATIVE_SHARE_BYTES, can_offer_native_file_share
from nicegui_app.ui.roster_message import group_message, next_wording_check
from nicegui_app.ui.roster_themes import current_roster_theme, roster_theme_appearance


def _prepare(portal, identity, version, page, appearance):
    # The download owner checks the original snapshot on issue and again on GET.
    saved, published_at, clock = capture(portal, identity, version, for_group=True)
    shared = share_document(saved)
    if appearance is None:
        catalog = portal.roster_workspace().export_profiles()
        style = next(item for item in catalog.profiles if item.profile.profile_id == catalog.default_id)
        options = HeadRosterExportOptions('png', page=page, profile=style.profile, profile_version=style.version)
    else:
        options = HeadRosterExportOptions('png', page=page, style='custom', appearance=appearance)
    section, pages = options.section(shared if shared.presentation.rows else saved)
    days = tuple(day.duty_date for day in section.days)
    private = shared.presentation is not saved.presentation
    if not shared.presentation.rows or not any(cell.state is not RosterCellState.NOT_APPLICABLE for row in section.rows for cell in row.cells):
        return days, pages, private, None, None
    image = prepare_group_image(shared, options)
    filename, media, content = image.file
    if not can_offer_native_file_share(content, media_type=media):
        raise ValueError('The selected image cannot be shared.')
    ticket = portal.head_issue_export(saved, image)
    message = None
    if shared.presentation.status == 'published':
        message = group_message(
            days, version=version, published_at=published_at, reference=clock.reference,
            weekly=section.mode == 'weekly', online=not clock.policy.missing_for('exchange'),
            closed=all(day.state == 'day_closed' for day in section.days),
            head=portal._study_scope.selection is None)
        message['validFor'] = next_wording_check(clock.reference)
    return days, pages, private, dict(url='/api/generated-download/' + ticket.token, filename=filename), message


class ShareImage(Element, component='head_sharing.js'):
    def __init__(self, portal, identity, version, *, draft, dialog, ready, denied):
        super().__init__()
        appearance = roster_theme_appearance(current_roster_theme())
        self._props.update(lease=NATIVE_SHARE_LEASE_SECONDS * 1000, maxSize=MAX_NATIVE_SHARE_BYTES)
        self._props['labels'] = {key: L(zh, en) for key, zh, en in (
            ('loading', '正在核對版本並準備圖片…', 'Checking the version and preparing the image…'),
            ('zoom', '放大圖片', 'Enlarge image'),
            ('fit', '縮回整張圖片', 'Fit image'),
            ('choose', '選擇 WhatsApp 群組', 'Choose a WhatsApp group'),
            ('instructions', '請在 WhatsApp 核對群組及訊息。', 'Check the group and message in WhatsApp.'),
            ('fallback', '下載後在 WhatsApp 加入圖片。', 'Download the image, then attach it in WhatsApp.'),
            ('message', '群組訊息', 'Group message'),
            ('copy', '複製訊息', 'Copy message'),
            ('copied', '已複製訊息。', 'Message copied.'),
            ('manual', '請手動複製已選取的訊息。', 'Copy the selected message manually.'),
            ('original', '還原建議文字', 'Restore original'),
            ('onlineSwap', '改用網上互調', 'Suggest an online swap'),
            ('addLink', '加入登入連結', 'Add sign-in link'),
            ('reviewText', '已保留你的修改。請核對日期和時限。', 'Your edits are here. Check the dates and deadline.'),
            ('checkTime', '請重新核對更表日期和調更時限。', 'Check the dates and deadline again.'),
            ('imageOnly', '只分享圖片', 'Share image only'),
            ('download', '下載圖片', 'Download image'),
            ('private', '已略去不對外分享的當值。', 'Internal duties are omitted.'),
            ('empty', '這一頁沒有可分享的當值。', 'No duties on this page can be shared.'),
            ('previous', '上一頁', 'Previous'),
            ('next', '下一頁', 'Next'),
            ('refresh', '重新核對版本', 'Check version again'),
            ('unavailable', '請重新載入更表，核對版本及權限。', 'Reload the roster to check the version and your access.'),
            ('expired', '分享前請重新核對版本。', 'Check the version again before sharing.'),
            ('cancel', '已取消分享。', 'Sharing cancelled.'),
            ('done', '已交給裝置處理，請在所選程式確認。', 'Check the result in the app you chose.'),
            ('close', '關閉', 'Close'),
        )}
        status = (L('草稿，僅供核對', 'Draft for review only') if draft else
                  L('首次發布', 'First publication') if version == 1 else L('更表已更新', 'Updated roster'))
        active = False

        async def request(event):
            nonlocal active
            data = event.args
            if active or not isinstance(data, dict) or not ready():
                return
            sequence, page = data.get('sequence'), data.get('page')
            if type(sequence) is not int or type(page) is not int or page < 1:
                return
            active = True
            try:
                days, pages, private, file, message = await run.io_bound(_prepare, portal, identity, version, page, appearance)
                if not self.is_deleted and ready():
                    caption = f'{status} · v{version}\n{date_selection_text(days)}'
                    if pages > 1:
                        caption += f' · {page}/{pages}'
                    from nicegui_app.services.member_communications import configured_member_origin
                    origin = configured_member_origin() if not draft else None
                    self.run_method('receive', sequence, dict(caption=caption, pages=pages, private=private, message=message,
                                                             link=origin + '/members' if origin else '', file=file))
            except PermissionError:
                dialog.run_method('close')
                denied()
            except (LookupError, ValueError, RuntimeError, OSError):
                if not self.is_deleted:
                    self.run_method('receive', sequence, None)
            finally:
                active = False

        self.on('prepare', request)


def _title(draft):
    return L('分享草稿圖片', 'Share draft image') if draft else L('分享更表', 'Share roster')


def open_group_share(portal, owner, identity, version, *, ready, denied, draft=False):
    if not ready() or getattr(owner, '_head_export_request', None):
        return
    with native_dialog(title=_title(draft), description='', test_id='head-share-dialog') as dialog:
        dialog.classes('sy-image-handoff')
        panel = ShareImage(portal, identity, version, draft=draft, dialog=dialog,
                           ready=ready, denied=denied).classes('w-full')

    mount_dialog(owner, dialog)
    panel.run_method('load', 1)


def share_image_button(portal, owner, source, *, draft=False, available=None):
    def ready():
        return owner.alive() and not owner.navigation_locked() and (available is None or available())

    def open_image():
        if ready():
            open_group_share(portal, owner, *source(), ready=ready, denied=owner.deny, draft=draft)

    return action(_title(draft), icon='share', variant='secondary', on_click=open_image, test_id='head-share-image')


def mount_dialog(owner, dialog):
    def dispose():
        if getattr(owner, '_head_export_cleanup', None) is dispose:
            owner._head_export_cleanup = owner._head_export_request = None
        if not dialog.is_deleted:
            dialog.delete()

    owner._head_export_request = dialog
    _bind_export_cleanup(owner, dispose)
    dialog.on('close', dispose)
    dialog.run_method('showModal')


def published_sharing(portal, owner, publication):
    from nicegui_app.ui.head_roster_email import open_roster_email
    share_image_button(portal, owner, lambda: (publication.identity.value, publication.version))
    if portal._study_scope.selection is None:
        action(L('電郵通知', 'Notify by email'), icon='mail_outline', variant='secondary',
               on_click=lambda: open_roster_email(portal, owner, publication), test_id='head-email-roster')
