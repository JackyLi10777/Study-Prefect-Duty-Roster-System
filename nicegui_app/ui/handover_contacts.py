"""Contact and routing card shared by the role guide and the handover rehearsal."""
import json

from nicegui import ui

from nicegui_app.contact import mailto_href
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.trial_navigation import guarded_navigation_link


def handover_contacts(*, audience: str, contacts: dict | None = None) -> None:
    """Only include destinations and contact fields available on the hosting surface."""
    directory = audience in ('head', 'operator', 'guest')
    if directory:
        _new_head_setup()
    title = L('交接聯絡人', 'Handover contacts') if directory else L('聯絡與支援', 'Contacts and support')
    with ui.element('section').classes('w-full space-y-2').props(
        'aria-labelledby=handover-directory-heading data-testid=handover-directory'
    ):
        ui.label(title).classes('text-xl font-semibold').props(
            'id=handover-directory-heading role=heading aria-level=2')
        with ui.column().classes('w-full gap-3').props('data-testid=handover-directory-body') as body:
            if directory:
                ui.label(L('交接時只分享程式連結。舊站資料及備份由校方指定人員保管。',
                           'Share only the code link. The school’s designated custodian keeps the existing data and backups.'))
            with ui.element('article').classes('w-full').props('data-testid=handover-directory-roster'):
                ui.label(L('更表或名冊更正 · 當屆 Head Study Prefect',
                           'Roster or member list corrections · Current Head Study Prefect')).classes('font-semibold')
                if audience in ('head', 'member'):
                    head = contacts and contacts.get('head')
                    if head:
                        contact_fields(head, 'head')
                    else:
                        ui.label(L('Head 聯絡資料待本屆確認。', 'Head contact pending confirmation for this year.')
                                 if contacts is not None else L('暫時無法讀取 Head 聯絡資料；請重新載入核對。',
                                 'Head contact could not be read. Reload to check again.')).props('data-testid=member-head-contact-pending')
                    if audience == 'head':
                        destination('排表與發布', 'Prepare and publish rosters', '/members/head/rosters')
                        destination('學年隊籍', 'School-year memberships', '/members/head/memberships')
                    else:
                        destination('我的當值', 'My duties', '/members')
                elif audience == 'reader':
                    destination('查看已發布更表', 'View published rosters', '/members/rosters')
                else:
                    destination('使用說明：學年交接', 'Guide: annual handover', '/guide#guide-annual-handover')
            with ui.element('article').classes('w-full').props('id=handover-site-contact data-testid=handover-directory-site'):
                ui.label(L('網站故障 · 網站營運者',
                           'Website issues · Website operator')).classes('font-semibold')
                operator = contacts and contacts.get('operator')
                if operator and operator.get('configured'):
                    contact_fields(operator, 'operator')
                elif contacts is not None and directory:
                    ui.label(L('網站營運者聯絡資料待設定。', 'Website operator contact is not configured.'))
                elif contacts is None and audience in ('head', 'member'):
                    ui.label(L('暫時無法讀取網站聯絡資料，請重新載入。',
                               'Website contact could not be read. Reload to check again.'))
                if audience in ('head', 'member', 'reader'):
                    destination('報告問題', 'Report a problem', '/members/support')
                elif audience == 'operator':
                    destination('支援中心', 'Support centre', '/support')
                else:
                    destination('使用說明', 'Operator guide', '/guide')
            if directory:
                with ui.element('article').classes('w-full').props('data-testid=handover-directory-custody'):
                    ui.label(L('備份或復原 · 獲授權的維護／保管人',
                               'Backup or restore · Authorised maintainer or custodian')).classes('font-semibold')
                    ui.label(L('請由持續網站營運者確認現任保管人及聯絡方式。只有獲授權人員可核對副本及執行復原。',
                               'Ask the continuing operator to confirm the current custodian and contact details. Only authorised staff can verify backups or perform a restore.'))
                    if audience == 'operator':
                        destination('設定 → 備份與復原', 'Settings → Backup and restore',
                                    '/settings?task=maintenance').props('data-testid=handover-maintenance-guidance')
                    else:
                        ui.link(L('查看網站營運者聯絡方法', 'Find the website operator’s contact details'),
                                '#handover-site-contact').classes('min-h-11 inline-flex items-center')

            else:
                ui.label(L('如需復原資料，請聯絡網站營運者，由獲授權人員處理。',
                    'For data recovery, contact the website operator. Only authorised staff can restore data.'))

        if not directory and not (contacts and (contacts.get('head') or (contacts.get('operator') or {}).get('configured'))):
            return
        copied = ui.label().classes('text-sm').props('role=status aria-live=polite')
        copy = ui.button(L('複製聯絡資料', 'Copy contact details'), icon='content_copy').props(
            'flat data-testid=handover-directory-copy')
        # A user-initiated copy contains only the visible card. Exclude hrefs, tokens and backend paths.
        copy.on('click', js_handler="""async () => {
            const content = document.getElementById('c%s')?.innerText;
            const notice = document.getElementById('c%s');
            if (!content || !notice) return;
            try {
                await navigator.clipboard.writeText(content);
                notice.textContent = %s;
            } catch {
                window.prompt(%s, content);
                notice.textContent = %s;
            }
        }""" % (body.id, copied.id, json.dumps(L('已複製聯絡資料。', 'Contact details copied.')),
                json.dumps(L('請選取並複製聯絡資料。', 'Select and copy the contact details.')),
                json.dumps(L('可手動複製聯絡資料。', 'You can copy the contact details manually.'))))

def _new_head_setup() -> None:
    from nicegui_app.config import PROJECT_ROOT

    with ui.expansion(L('新任 Head 在新機安裝', 'Set up a new Head’s PC'), icon='laptop_windows').classes(
        'w-full').props('data-testid=head-device-setup'):
        ui.label(L('Windows x64 · 從 GitHub 安裝。新站的名冊、更表及當值次數由零開始。',
                   'Windows x64 · Install from GitHub with an empty team, roster and duty history.'))
        guide = PROJECT_ROOT / 'docs' / 'HEAD_HANDOVER.md'
        text = guide.read_text(encoding='utf-8') if guide.is_file() else ''
        _, _, block = text.partition('```text')
        prompt, closing, _ = block.partition('```')
        prompt = prompt.strip()
        if not closing or not prompt:
            ui.link(L('查看英文安裝指引', 'Open the setup guide'),
                    'https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System/blob/main/docs/HEAD_HANDOVER.md',
                    new_tab=True).props('rel="noopener noreferrer"')
            return
        copy = ui.button(L('複製 AI 安裝指令', 'Copy setup prompt'), icon='content_copy').props(
            'outline no-caps data-testid=head-setup-copy')
        result = ui.label().classes('text-sm').props('role=status aria-live=polite')
        field = ui.textarea(value=prompt).classes('w-full').props(
            'outlined readonly rows=7 lang=en aria-label="AI setup prompt" spellcheck=false data-testid=head-setup-prompt')
        copy.on('click', js_handler="""async () => {
            const field = document.getElementById('c%s');
            const result = document.getElementById('c%s');
            try {
                await navigator.clipboard.writeText(field.value);
                result.textContent = %s;
            } catch {
                field.focus();
                field.select();
                result.textContent = %s;
            }
        }""" % (field.id, result.id, json.dumps(L('已複製英文指令。', 'Setup prompt copied.')),
                json.dumps(L('已選取指令，請手動複製。', 'Prompt selected. Copy it manually.'))))


def contact_fields(value, kind):
    if kind == 'operator':
        ui.label(value['name']).props('data-testid=member-operator-name')
    ui.link(value['email'], mailto_href(value['email'])).props(f'data-testid=member-{kind}-email')
    if value.get('phone'):
        ui.label(value['phone']).props(f'data-testid=member-{kind}-phone')


def destination(zh, en, path):
    return guarded_navigation_link(ui.link(L(zh, en), path).classes('mr-3 min-h-11 inline-flex items-center'))
