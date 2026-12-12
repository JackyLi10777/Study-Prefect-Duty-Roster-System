"""One saved revision, a private preview and a deliberate device handoff."""
from nicegui import run
from nicegui.element import Element

from nicegui_app.services.head_roster_exports import HeadRosterExportOptions, prepare_group_image, share_document
from nicegui_app.services.roster_export_session import NATIVE_SHARE_LEASE_SECONDS
from nicegui_app.services.roster_presentation import RosterCellState
from nicegui_app.ui.components import action, native_dialog
from nicegui_app.ui.date_display import date_selection_text
from nicegui_app.ui.head_exports import _bind_export_cleanup
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.native_file_share import MAX_NATIVE_SHARE_BYTES, can_offer_native_file_share
from nicegui_app.ui.roster_themes import current_roster_theme, roster_theme_appearance


def _prepare(portal, identity, version, page, appearance):
    # The download owner checks the original snapshot on issue and again on GET.
    saved = portal.head_export_document(identity, expected_version=version)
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
        return days, pages, private, None
    image = prepare_group_image(shared, options)
    filename, media, content = image.file
    if not can_offer_native_file_share(content, media_type=media):
        raise ValueError('The selected image cannot be shared.')
    ticket = portal.head_issue_export(saved, image)
    return days, pages, private, dict(url='/api/generated-download/' + ticket.token, filename=filename)


class ShareImage(Element, component='head_sharing.js'):
    def __init__(self, portal, owner, identity, version, *, draft, dialog):
        super().__init__()
        appearance = roster_theme_appearance(current_roster_theme())
        self._props.update(lease=NATIVE_SHARE_LEASE_SECONDS * 1000, maxSize=MAX_NATIVE_SHARE_BYTES)
        self._props['labels'] = {key: L(zh, en) for key, zh, en in (
            ('loading', '正在核對版本並準備圖片…', 'Checking the version and preparing the image…'),
            ('zoom', '放大圖片', 'Enlarge image'),
            ('fit', '縮回整張圖片', 'Fit image'),
            ('choose', '選擇 WhatsApp 群組', 'Choose a WhatsApp group'),
            ('instructions', '請在分享選單選擇 WhatsApp，再核對群組。', 'Choose WhatsApp in the share sheet and check the group.'),
            ('fallback', '請下載圖片，再於 WhatsApp 選擇群組及加入圖片。', 'Download the image, then attach it in the WhatsApp group.'),
            ('download', '下載圖片', 'Download image'),
            ('private', '已略去不對外分享的當值。', 'Internal duties are omitted.'),
            ('empty', '這一頁沒有可分享的當值。', 'No duties on this page can be shared.'),
            ('previous', '上一頁', 'Previous'),
            ('next', '下一頁', 'Next'),
            ('refresh', '重新準備圖片', 'Prepare image again'),
            ('unavailable', '請重新載入更表，核對版本及權限。', 'Reload the roster to check the version and your access.'),
            ('expired', '分享前請重新核對版本。', 'Check the version again before sharing.'),
            ('cancel', '已取消分享。', 'Sharing cancelled.'),
            ('done', '已交給裝置處理，請在所選程式確認。', 'Check the result in the app you chose.'),
            ('close', '關閉', 'Close'),
        )}
        status = L('草稿，僅供核對', 'Draft for review only') if draft else L('已發布更表', 'Published roster')
        active = False

        async def request(event):
            nonlocal active
            data = event.args
            if active or not isinstance(data, dict) or not owner.alive() or owner.navigation_locked():
                return
            sequence, page = data.get('sequence'), data.get('page')
            if type(sequence) is not int or type(page) is not int or page < 1:
                return
            active = True
            try:
                days, pages, private, file = await run.io_bound(_prepare, portal, identity, version, page, appearance)
                if not self.is_deleted and owner.alive() and not owner.navigation_locked():
                    caption = f'{status} · v{version}\n{date_selection_text(days)}'
                    if pages > 1:
                        caption += f' · {page}/{pages}'
                    from nicegui_app.services.member_communications import configured_member_origin
                    origin = configured_member_origin() if not draft else None
                    self.run_method('receive', sequence, dict(caption=caption, pages=pages, private=private,
                                                             link=origin + '/members' if origin else '', file=file))
            except PermissionError:
                dialog.run_method('close')
                owner.deny()
            except (LookupError, ValueError, RuntimeError, OSError):
                if not self.is_deleted:
                    self.run_method('receive', sequence, None)
            finally:
                active = False

        self.on('prepare', request)


def share_image_button(portal, owner, source, *, draft=False, available=None):
    title = L('分享草稿圖片', 'Share draft image') if draft else L('分享更表圖片', 'Share roster image')

    def open_image():
        if not owner.alive() or owner.navigation_locked() or getattr(owner, '_head_export_request', None):
            return
        if available is not None and not available():
            return
        identity, version = source()
        with native_dialog(title=title, description='', test_id='head-share-dialog') as dialog:
            dialog.classes('sy-image-handoff')
            panel = ShareImage(portal, owner, identity, version, draft=draft, dialog=dialog).classes('w-full')

        mount_dialog(owner, dialog)
        panel.run_method('load', 1)

    return action(title, icon='share', variant='secondary', on_click=open_image, test_id='head-share-image')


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
