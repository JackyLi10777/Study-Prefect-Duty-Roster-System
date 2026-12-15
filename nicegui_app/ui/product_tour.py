"""Read-only pointers into already rendered workspaces."""
import hashlib
from pathlib import Path

from nicegui import ui
from nicegui.element import Element

from nicegui_app.ui.i18n import ZH_HK, current_locale
from nicegui_app.ui.preferences import sound_scope
from nicegui_app.ui.member_surface import has_study_work_access


class ProductTour(Element, component='product_tour.js'):
    pass


def render_product_tour(context, path, query, home):
    role = context['role']
    steps = []
    groups = []
    zh = current_locale() == ZH_HK

    def word(chinese, english):
        return chinese if zh else english

    def step(target, chinese_title, english_title, chinese_text, english_text, *, within=None):
        selector = f'[data-testid="{target}"]'
        steps.append({'selector': f'{within} {selector}' if within else selector,
            'title': word(chinese_title, english_title), 'text': word(chinese_text, english_text)})

    if has_study_work_access(context):
        from nicegui_app.ui.head_workflow_tour import head_tour_groups
        groups = head_tour_groups(context, path, query, word)
    if not groups and not context.get('readerOnly') and (
        path.startswith('/members/exchanges/') or path in {'/members/cover/new', '/members/reciprocal/new'}
    ):
        from nicegui_app.ui.member_workflow_tour import member_tour_groups
        groups = member_tour_groups(context, path, query, word)

    if path == '/members' and not context.get('readerOnly'):
        if 'publication' in query:
            step('notice-duty-version', '這張更表', 'This roster',
                '這裏顯示通知所連結更表的現行版本。', 'Check which version of the linked roster is current.')
        else:
            step('member-empty', '我的當值', 'My duties',
                '有下一次當值時，這裏會列出日期及時段；暫無安排時會顯示提示。',
                'Check the date and time of your next duty here. A message appears when none is scheduled.')
            steps[-1]['selector'] += ', [data-testid="member-duty"] .member-duty-when'
        step('member-duty-calendar-view', '個人月曆', 'Duty calendar',
            '選「月曆」，再選日期，即可查看當天所有當值。', 'Choose Calendar, then a date to see all your duties that day.')
        step('member-notifications', '我的通知', 'My notifications',
            '有更表更新時，從通知連結核對你目前的安排。', 'Follow a roster notice to check your current assignment.')
        step('feature-search-open', '找功能', 'Find a feature',
            '輸入「代崗」或「使用說明」，尋找你可用的入口。', 'Search for “cover” or “help” to find the tools available to you.')
    elif has_study_work_access(context) and path == '/members/head':
        step('head-desk-generate', '排表與草稿', 'Prepare a draft',
            '在這裏建立或繼續草稿，核對人選及空缺。', 'Start or continue a draft and check assignments and vacancies.')
        step('head-desk-published', '已發布更表及調更', 'Published rosters and changes',
            '選擇當值週，再點選當值就可登記已議定的調更。', 'Choose a week, then a duty to record an agreed change.')
        step('head-work-queue', '待處理申請', 'Requests to handle',
            '選擇申請類別，直接查看仍需處理的項目。', 'Select a category to see requests that still need attention.')
    elif path == '/members/rosters' and context.get('readerOnly'):
        step('reader-empty', '暫無已發布更表', 'No published rosters yet',
            '目前沒有可供閱覽的更表。更表發布後，回到這一頁即可按週次查看。',
            'There are no published rosters to view yet. Once a roster is published, return here to find it by week.')
        step('reader-period', '當值週次', 'Roster dates',
            '先對照日期，確定正在查看哪一份當值表。', 'Check the date range to identify the roster you need.')
        step('reader-publication-status', '已發布版本', 'Published version',
            '週次旁的版號標示目前可查看的版本。', 'The version beside the dates identifies the current publication.')
        step('workspace-week-view', '查看整週安排', 'Read the weekly roster',
            '可切換每日或整週檢視，核對日期、房間和崗位。', 'Switch between day and week views to check dates, rooms and duties.')
        step('reader-picker', '切換更表', 'Switch rosters',
            '選擇另一份已發布的更表，核對日期與崗位。', 'Choose another published roster to see its dates and duties.')
        step('feature-search-open', '找功能', 'Find a feature',
            '輸入「說明」等關鍵字，尋找你的帳戶可用的功能。',
            'Search for a term such as “help” to find the tools available to your account.',
            within='body:has([data-testid="reader-empty"])')
    elif context['systemAdministrator'] and path == '/members/security/manage':
        step('admin-task-accounts', '帳戶與存取', 'Accounts and access',
            '從這裏核對登入帳戶與存取狀態。', 'Review account sign-in and access here.')
        step('admin-task-teacher-access', '老師閱表授權', 'Teacher reader access',
            '要核對老師能否閱表，請選這項授權工作。', 'Use this task to review a teacher’s roster access.')
        step('admin-task-study', '隊伍工作範圍', 'Team scope',
            '在這裏選擇要處理的學年。', 'Select the school year you want to work on.')
    elif role == 'operator' and path == '/':
        step('dashboard-week-start', '當值日期', 'Roster dates',
             '常規週表由星期一排至星期五。', 'The weekly roster runs from Monday to Friday.')
        step('dashboard-next-action', '下一步', 'Next step',
             '從這裏開始排表、核對草稿或查看已發布的更表。', 'Start planning, review a draft or open the published roster here.')
        step('feature-search-open', '找功能', 'Find a feature',
            '輸入工作名稱，可找到目前身份可用的入口。', 'Type a task name to find an available tool.')
    elif not groups:
        return

    # Reuse the existing keyed, verified-account preference identity. A grant
    # change gets a separate tour; session IDs, mailboxes and names stay out.
    owner = sound_scope()
    scope = hashlib.sha256(f'tour/1:{owner}:{role}:{context["teamHead"]}:{context["systemAdministrator"]}'.encode()).hexdigest() if owner else ''
    offer = (path == home or context['systemAdministrator'] and path == '/members/security/manage') and (
        not query or path == '/members/head' and list(query.multi_items()) == [('task', 'overview')])
    ui.add_css(Path(__file__).with_suffix('.css').read_text(encoding='utf8'))
    tour = ProductTour()
    tour._props.update(steps=steps, groups=groups, scope=scope, offer=offer and not groups, labels={
        'region': word('操作導覽', 'Product tour'), 'replay': word('操作導覽', 'Take a tour'),
        'skip': word('略過教學', 'Skip tour'), 'previous': word('上一步', 'Previous'),
        'next': word('下一步', 'Next'), 'finish': word('完成', 'Finish'),
        'resume': word('在這裏繼續', 'Continue here'),
        'step': word('第 {current} 步，共 {total} 步', 'Step {current} of {total}'),
        'unavailable': word('目前沒有可導覽的項目。', 'No tour steps are available here yet.'),
    })
