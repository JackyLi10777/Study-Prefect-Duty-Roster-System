"""Signed role reading surface; no roster or administrative authority."""
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.devotional import render_devotional_reading


@ui.page('/members/devotional')
async def devotional_page():
    with surface(L('經文與默想', 'Scripture and reflection')):
        try:
            await run.io_bound(get_member_portal().help_context)
        except PermissionError:
            ui.label(L('請先驗證身份，再開啟此頁。', 'Verify your identity before opening this page.'))
            ui.link(L('登入', 'Sign in'), '/auth/member')
            return
        from nicegui_app.ui.trial_navigation import navigation_context
        role = (navigation_context() or {}).get('role')
        home, label = {
            'head': ('/members/head', L('返回 Head 工作台', 'Back to the Head workbench')),
            'teacher': ('/members/rosters', L('返回已發布更表', 'Back to published rosters')),
            'system_administrator': ('/members/security/manage', L('返回系統管理', 'Back to system administration')),
        }.get(role, ('/members', L('返回我的當值', 'Back to my duties')))
        render_devotional_reading(return_to=home, return_label=label)
