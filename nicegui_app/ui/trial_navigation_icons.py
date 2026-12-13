"""Fixed decorative SVG parts for the synthetic trial's navigation stories.

The caller retains the link's accessible name and authority. These drawings
describe destinations, never account, delivery or verification outcomes.
"""

_CALENDAR_FRAME = (
    '<g class="story-calendar-frame" data-part="frame">'
    '<rect x="3" y="5" width="18" height="16" rx="2"/>'
    '<path d="M7 3v4m10-4v4M3 10h18"/></g>'
)

_ICONS = {
    'table_chart': ('workspace', '<rect x="3" y="4" width="18" height="17" rx="2"/><path d="M3 10h18M9 10v11M15 10v11"/><path class="story-decoration" d="m6 6 1 1 2-2"/>'),
    'history': ('history', '<path d="M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v6l4 2"/>'),
    'analytics': ('report', '<path d="M4 3v18h17M8 16v-5m5 5V7m5 9v-8"/><path class="story-decoration" d="m7 7 5-3 6 1"/>'),
    'campaign': ('support', '<path d="m3 9 13-5v16L3 15zM7 16l1 5h4l-2-4M19 8l3-2m-3 6h3m-3 4 3 2"/>'),
    'menu_book': ('reading', '<path d="M12 5c-3-2-6-2-10-1v15c4-1 7-1 10 1 3-2 6-2 10-1V4c-4-1-7-1-10 1v15M5 8h4m-4 4h4m6-4h4m-4 4h4"/>'),
    'manage_accounts': ('governance', '<circle cx="9" cy="7" r="3"/><path d="M3 19v-3c0-4 12-4 12 0M18 11v10m-4-5h8"/>'),
    'fact_check': ('checklist', '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="m7 8 1 1 2-2m-3 7 1 1 2-2m3-5h4m-4 6h4"/>'),
    'groups': ('membership', '<circle cx="12" cy="7" r="3"/><path d="M6 21v-4c0-5 12-5 12 0v4M3 6a3 3 0 0 1 2 5M21 6a3 3 0 0 0-2 5M2 20v-4c0-2 1-3 3-3m17 7v-4c0-2-1-3-3-3"/>'),
    'person_remove': ('departure', '<circle cx="8" cy="7" r="3"/><path d="M2 21v-4c0-5 12-5 12 0v4m2-10h6"/>'),
    'compare_arrows': ('transfer', '<path d="M3 7h16l-4-4m6 14H5l4 4M3 7l4 4m14 6-4-4"/>'),
    'space_dashboard': ('dashboard',
        '<g class="story-dashboard-left" data-part="left-panel">'
        '<rect x="3" y="4" width="7" height="16" rx="1.5"/></g>'
        '<g class="story-dashboard-top" data-part="top-panel">'
        '<rect x="14" y="4" width="7" height="6" rx="1.5"/></g>'
        '<g class="story-dashboard-bottom" data-part="bottom-panel">'
        '<rect x="14" y="14" width="7" height="6" rx="1.5"/></g>'),
    'event_available': ('calendar', _CALENDAR_FRAME +
        '<g class="story-calendar-sheet" data-part="sheet">'
        '<path d="M7 14h2m6 0h2M7 17.5h2m6 0h2"/></g>'
        '<g class="story-calendar-corner" data-part="page-corner">'
        '<path d="M16 21v-4h5"/></g>'),
    'calendar_month': ('calendar', _CALENDAR_FRAME +
        '<g class="story-calendar-sheet" data-part="sheet">'
        '<path d="M7 13.5h1m3.5 0h1m3.5 0h1M7 17h1m3.5 0h1m3.5 0h1"/></g>'
        '<g class="story-calendar-corner" data-part="page-corner">'
        '<path d="M16 21v-4h5"/></g>'),
    'date_range': ('availability', _CALENDAR_FRAME +
        '<g class="story-availability-left" data-part="first-cell">'
        '<rect x="6" y="13" width="4" height="4" rx=".7"/></g>'
        '<g class="story-availability-right" data-part="second-cell">'
        '<rect x="14" y="13" width="4" height="4" rx=".7"/></g>'),
    'notifications_none': ('bell',
        '<g class="story-bell-cap" data-part="bell">'
        '<path d="M5 17h14l-2-3v-4a5 5 0 0 0-10 0v4zM11 4V3h2v1"/></g>'
        '<g class="story-bell-clapper" data-part="clapper">'
        '<path d="M10 20a2.2 2.2 0 0 0 4 0"/></g>'
        '<g class="story-decoration story-bell-echo" data-part="echo">'
        '<path d="M3 9a10 10 0 0 1 1-4m17 4a10 10 0 0 0-1-4"/></g>'),
    'swap_horiz': ('exchange',
        '<g class="story-exchange-upper" data-part="outgoing-arrow">'
        '<path d="M3 8h15m-3-3 3 3-3 3"/></g>'
        '<g class="story-exchange-lower" data-part="return-arrow">'
        '<path d="M21 16H6m3-3-3 3 3 3"/></g>'),
    'admin_panel_settings': ('shield',
        '<g class="story-shield-shell" data-part="shield">'
        '<path d="m12 3 8 3v6c0 4.5-3.3 7.3-8 9-4.7-1.7-8-4.5-8-9V6z"/></g>'
        '<g class="story-decoration story-shield-trace" data-part="inner-trace">'
        '<path d="M6.5 8v3"/></g>'
        '<g class="story-shield-shackle" data-part="shackle">'
        '<path d="M9.5 12v-2a2.5 2.5 0 0 1 5 0v2"/></g>'
        '<g class="story-shield-lock" data-part="lock">'
        '<rect x="8" y="12" width="8" height="7" rx="1.5"/></g>'
        '<g class="story-shield-keyhole" data-part="keyhole">'
        '<circle cx="12" cy="15" r=".6" fill="currentColor" stroke="none"/>'
        '<path d="M12 15.5v1.2"/></g>'),
    'help_outline': ('help',
        '<g class="story-help-frame" data-part="question-frame">'
        '<circle cx="12" cy="12" r="8.5"/></g>'
        '<g class="story-help-curve" data-part="question">'
        '<path d="M9.4 9a2.7 2.7 0 0 1 5.2 1c0 1.9-2.6 2-2.6 3.8"/></g>'
        '<g class="story-help-dot" data-part="question-dot">'
        '<circle cx="12" cy="17" r=".85" fill="currentColor" stroke="none"/></g>'
        '<g class="story-decoration story-help-hint-first" data-part="first-hint">'
        '<path d="m18.5 3 1-1.5"/></g>'
        '<g class="story-decoration story-help-hint-second" data-part="second-hint">'
        '<path d="m21 5.5 1.8-.5"/></g>'),
    'badge': ('identity',
        '<g class="story-id-card" data-part="card">'
        '<rect x="3" y="5" width="18" height="15" rx="2"/></g>'
        '<g class="story-id-portrait" data-part="portrait">'
        '<circle cx="8" cy="11" r="2"/>'
        '<path d="M5.5 16a2.5 2.5 0 0 1 5 0"/></g>'
        '<g class="story-id-lines" data-part="details">'
        '<path d="M13 10h5m-5 3h4m-4 3h3"/></g>'
        '<g class="story-id-clip" data-part="clip">'
        '<rect x="9" y="3" width="6" height="4" rx="1"/></g>'),
    'inventory_2': ('archive',
        '<g class="story-archive-body" data-part="box">'
        '<path d="M5 9v11h14V9m-9 4h4"/></g>'
        '<g class="story-decoration story-archive-paper" data-part="paper">'
        '<rect x="8" y="2" width="8" height="8" rx=".7"/>'
        '<path d="M10 5h4m-4 2h3"/></g>'
        '<g class="story-archive-lid" data-part="lid">'
        '<rect x="3" y="5" width="18" height="4" rx="1"/></g>'),
    'switch_account': ('people',
        '<g class="story-people-back" data-part="back-card">'
        '<path d="M8 3h11a2 2 0 0 1 2 2v11"/>'
        '<circle cx="14" cy="8" r="1.6"/>'
        '<path d="M11.5 12a2.5 2.5 0 0 1 5 0"/></g>'
        '<g class="story-people-front" data-part="front-card">'
        '<rect x="3" y="7" width="14" height="14" rx="2"/>'
        '<circle cx="10" cy="12" r="2"/>'
        '<path d="M6.5 18a3.5 3.5 0 0 1 7 0"/></g>'),
}


def navigation_icon(name: str) -> str:
    """Return one allowlisted drawing; unknown destination icons fail clearly."""
    family, body = _ICONS[name]
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
        'viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" '
        'aria-hidden="true" focusable="false" class="trial-story-icon" '
        f'data-story="{family}">{body}</svg>'
    )
