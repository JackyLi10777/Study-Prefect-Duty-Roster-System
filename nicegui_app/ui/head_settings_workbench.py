"""Presentation only for existing Head school-year membership controls."""
from pathlib import Path
from nicegui import ui
from nicegui_app.ui.member_surface import L, has_study_work_access
from nicegui_app.ui.head_review_workbench import review_chrome, review_heading


def membership_chrome(protected, *, roles=None):
    links = [(L('個人設定', 'Personal settings'), '/members/security'),
             (L('使用說明', 'Help'), '/members/help')]
    if has_study_work_access(roles):
        links.insert(0, (L('Head 工作台', 'Head workbench'), '/members/head'))
        links.insert(1, (L('暫停或恢復編更', 'Pause or resume scheduling'), '/members/head/availability/manage'))
    review_chrome(protected, L('新學年隊籍', 'New school-year membership'), tuple(links))
    ui.add_css(Path(__file__).with_suffix('.css').read_text(encoding='utf8'))
    protected.classes('head-settings-workbench')


class MembershipDesk:
    def __init__(self):
        self.feedback = ui.column().classes('w-full gap-2')
        with ui.element('div').classes('head-membership-grid'):
            with ui.element('section').classes('head-membership-person').props('aria-label="'+L('選取人員與既有隊籍', 'Person and existing memberships')+'"'):
                review_heading(L('選擇人員', 'Select an existing person'))
                self.search = ui.column().classes('w-full gap-3')
                self.history = ui.column().classes('w-full gap-3')
                self.classification = ui.column().classes('w-full gap-3')
            with ui.element('section').classes('head-membership-enrol').props('aria-label="'+L('建立新學年隊籍', 'Create a school-year membership')+'"') as self.enrol:
                review_heading(L('建立新學年隊籍', 'Create a school-year membership'))
                self.enrol.set_visibility(False)
                self.year = ui.column().classes('w-full gap-3')
                self.dates = ui.element('div').classes('head-membership-fields')
                ui.label(L('如隊籍有效期至 8 月 31 日，請填寫 9 月 1 日為失效日期。',
                    'For a membership ending on 31 August, enter 1 September as the date it stops applying.')).classes('head-membership-note')
                self.profile = ui.element('div').classes('head-membership-fields')
                review_heading(L('本學年可當值日', 'Availability for this school year'), level=3)
                self.availability = ui.column().classes('w-full gap-3')
                self.options = ui.column().classes('w-full gap-3')
                review_heading(L('核對資料', 'Review and confirm'), level=3)
                self.confirmation = ui.column().classes('w-full gap-3')

    def arrange(self, *, search, history, classification, year, dates, profile, availability, options, confirmation):
        for container, controls in ((self.search, search), (self.history, (history,)),
                (self.classification, (classification,)), (self.year, (year,)), (self.dates, dates),
                (self.profile, profile), (self.availability, availability), (self.options, options),
                (self.confirmation, confirmation)):
            for control in controls:
                control.move(container)
