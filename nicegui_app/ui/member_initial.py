"""Default-off initial Member presentation; no authority or read owner."""
from datetime import date
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from nicegui import ui

from nicegui_app.config import member_home_renderer

from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.date_display import date_selection_text, history_time_text
from nicegui_app.ui.member_live import labels, present
from nicegui_app.ui.member_surface import L


def enabled():
    return member_home_renderer() == "B"


def text(value):
    return escape(str(value), quote=True)


def roster_day(value):
    day = date.fromisoformat(value)
    weekday = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')[day.weekday()]
    return f'{weekday} {day.day}/{day.month}'


def link(href, label, test_id="", *, classes=""):
    # The service supplies relative versioned workflow URLs. Reject any other
    # scheme/origin or path shape instead of interpreting user-controlled HTML.
    target = urlsplit(href)
    if (target.scheme or target.netloc or not target.path.startswith("/members/")
            or "\\" in href or any(p in {".", ".."} for p in target.path.split("/"))):
        raise ValueError("Initial presentation requires an existing Member destination")
    css = f' class="{text(classes)}"' if classes else ''
    return f'<a href="{text(href)}" data-testid="{text(test_id)}"{css}>{text(label)}</a>'


def render(snapshot, wording, *, shell_navigation=False):
    """Escape the same whitelisted, localized projection consumed by MemberLive."""
    s, l = snapshot, wording
    p = lambda value: f'<p>{text(value)}</p>'
    duty_key = lambda d: f'{d["scheduleId"]}:{d["seat"]}'
    clock = (s.get("referenceTime") or "")[:16]
    upcoming = sorted((d for d in s["ownDuties"] if clock and d["date"] + "T" + d["serviceEnd"] > clock),
                      key=lambda d: d["date"] + d["serviceStart"] + d["seat"] + d["scheduleId"])
    next_key = duty_key(upcoming[0]) if upcoming else ""
    notification = f'{l["notifications"]} · {s["unreadCount"]} {l["unread"]}' if s["unreadCount"] else l["notifications"]
    parts = ['<div class="member-live-links">', p(s["name"]),
             link('/members/notifications', notification, 'member-notifications'), '</div>']
    footer = '' if shell_navigation else (
        '<footer>' + link('/members/security', l["security"], 'member-security') +
        link('/members/devotional', l["reading"], 'optional-reading') + '</footer>')
    if s.get("membershipMessage"):
        return ''.join(parts) + p(s["membershipMessage"]) + footer
    if not s["membershipActive"]:
        parts.append(p(l["departed"]))
    has_more = len(s["ownDuties"]) > (1 if upcoming else 0)
    current = upcoming and upcoming[0]["date"] + "T" + upcoming[0]["serviceStart"] <= clock
    heading = l["inProgress"] if current else l["next"]
    parts += [f'<h2 data-b-duty-heading data-expanded="{attr(l["allDutyHeading"])}" data-collapsed="{attr(heading)}">'
              f'{text(l["allDutyHeading"] if has_more else heading)}</h2>']
    if not clock or not upcoming:
        parts.append(p(l["unknownTime"] if not clock else l["empty"] if s["ownDuties"]
                       else l["noAssigned"] if s.get("latestPublishedRoster") else l["noPublished"]))
    if has_more:
        parts.append(
            '<button type="button" aria-expanded="true" data-b-action="duties" data-testid="member-all-duties" '
            f'data-b-show-duties="{attr(l["allDuties"])}" data-b-hide-duties="{attr(l["nextOnly"])}">'
            f'{text(l["nextOnly"])}</button>'
        )
    today = date.fromisoformat(clock[:10]) if clock else None
    for d in s["ownDuties"]:
        day = date.fromisoformat(d["date"])
        date_text, weekday = date_selection_text([day], language=l["locale"]).splitlines()
        if today and (day - today).days in (0, 1):
            names = ("Today", "Tomorrow") if l["locale"] == "en" else ("今天", "明天")
            weekday = names[(day - today).days] + " · " + weekday
        parts += [f'<article class="member-live-duty" data-testid="member-duty" data-b-next="{str(duty_key(d) == next_key).lower()}">',
                  f'<div class="member-duty-when"><time datetime="{day.isoformat()}">{text(weekday)}</time>'
                  f'<strong><span>{text(date_text)}</span> · <span class="member-duty-hours">'
                  f'{text(d["serviceStart"])}–{text(d["serviceEnd"])}</span></strong></div>',
                  '<p class="member-duty-place"><span>'
                  + text((d.get("postLabelZh") if l["locale"] != "en" else None) or d.get("postLabel") or s["posts"][d["post"]])
                  + f' · {text(d.get("room") or "—")}</span>'
                  + f'<span class="member-live-muted">{text(l["version"])} v{text(d["version"])}</span></p>']
        if d.get("occupancyException") or d.get("assignmentException"):
            parts.append(p(l["exception"]))
        for status in ("externalHardConflict", "externalHardAccepted", "externalSoftWarning", "coordinationIncomplete"):
            if d.get(status):
                parts.append(p(l[status]))
        if d.get("reservation"):
            parts += [p(l["reserved"]), link('/members/exchanges/' + d["reservation"]["requestId"], l["reviewRequest"])]
        elif d["canSwap"]:
            query = urlencode({"publication": d["scheduleId"], "date": d["date"], "post": d["post"], "index": d["seatIndex"], "version": d["version"]})
            parts += ['<div class="member-live-links member-duty-actions">', link('/members/exchanges/new?' + query, l["swap"], "member-propose-exchange"),
                      link('/members/reciprocal/new?' + query, l["cover"], "member-propose-cover"),
                      link('/members/cover/new?' + query, l["oneWayCover"], "member-propose-one-way-cover"), '</div>']
        parts.append('</article>')
    if s["ownDuties"] and any(b["code"] == "EXCHANGE_POLICY_REQUIRED" for b in s["blockers"]):
        parts.append(p(l["policy"]))
    roster = s.get("latestPublishedRoster")
    if roster:
        period = date_selection_text(roster["dates"], language=l["locale"])
        if not s["ownDuties"] or any(d["scheduleId"] != roster.get("scheduleId") or d["version"] != roster["version"]
                                      for d in s["ownDuties"]):
            period += f'\n{l["version"]} v{roster["version"]}'
        closed_dates = {cell['date'] for cell in roster['cells'] if cell['state'] == 'day_closed'}
        all_closed = closed_dates.issuperset(roster['dates'])
        times = {(row['serviceStart'], row['serviceEnd']) for row in roster['rows'] if not row.get('variableContext')}
        common = len(times) == 1 and not any(row.get('variableContext') for row in roster['rows'])
        period_time = '–'.join(next(iter(times))) if common else ''
        time_label = 'Service time on open days' if closed_dates else 'Service time'
        parts += ['<div data-testid="member-latest-roster">',
                  '<p class="member-live-muted" style="white-space:pre-line" data-testid="member-roster-period">'
                  + text(period) + '</p>',
                  f'<details data-b-roster><summary>{text(l["viewRoster"])}</summary><p class="member-live-muted">{text(l["distribution"])}</p>',
                  f'<p class="member-roster-time">{time_label} {text(period_time)}</p>' if common and not all_closed else '',
                  f'<div class="member-live-table" tabindex="0" aria-label="{attr(l["roster"])}"><table>',
                  f'<caption>Version v{text(roster["version"])}</caption><thead><tr><th scope="col">Duty / Location</th>',
                  *[f'<th scope="col" data-day="{attr(value)}">{text(roster_day(value))}'
                    f'{"<br>Closed all day" if value in closed_dates else ""}</th>' for value in roster["dates"]],
                  '</tr></thead><tbody>']
        by_seat = {(c["date"], c["post"], c["seatIndex"]): c for c in roster["cells"]}
        for row in roster["rows"]:
            if row.get('variableContext'):
                heading = text(row.get("postLabel") or s["posts"][row["post"]])
            else:
                heading = text(row["displayLabel"])
                if not common and not all_closed:
                    heading += f'<br>{text(row["serviceStart"])}–{text(row["serviceEnd"])}'
            parts.append(f'<tr><th scope="row">{heading}</th>')
            for day_key in roster["dates"]:
                cell = by_seat.get((day_key, row["post"], row["seatIndex"]))
                state = cell['state'] if cell else None
                value = (cell['name'] + (' *' if cell.get('exception') else '') if state == 'assigned' else
                         {'vacant': 'Vacant', 'business_closed': 'Closed', 'unavailable': 'Unavailable'}.get(state, ''))
                context = (cell.get('context') if cell and row.get('variableContext')
                           and state not in ('not_applicable', 'day_closed') else None)
                detail = (f'<small class="member-live-muted" style="display:block">{text(context["displayLabel"])} · '
                          f'{text(context["serviceStart"])}–{text(context["serviceEnd"])}</small>') if context else ''
                label = ' aria-label="Closed all day"' if state == 'day_closed' else ''
                parts.append(f'<td{label}>{text(value)}{detail}</td>')
            parts.append('</tr>')
        parts += ['</tbody></table></div>', f'<button type="button" disabled>{text(l["caption"])}</button></details></div>']
    elif s["ownDuties"]:
        parts += [f'<h2>{text(l["roster"])}</h2>', p(l["noRoster"])]
    if shell_navigation:
        return ''.join(parts)
    parts.append(f'<h2>{text(l["requests"])}</h2>')
    if s["requests"]:
        parts.append(f'<details data-b-requests data-testid="member-request-progress"><summary>{text(l["requestProgress"])} ({len(s["requests"])})</summary><ul>')
        for request in s["requests"]:
            kind = l["requestExchange"] if request["type"] == "exchange" else l["requestAvailability"]
            parts.append('<li>' + link(request["href"], f'{kind} · {s["requestLabels"][request["id"]]}') + '</li>')
        parts.append('</ul></details>')
    else:
        parts.append(p(l["noRequests"]))
    if s["membershipActive"]:
        parts += [f'<nav class="member-live-links" aria-label="{attr(l["dutyShortcuts"])}">',
                  link('/members/exchanges', l["exchangeRequests"]), link('/members/reciprocal', l["obligations"], 'member-obligations'),
                  link('/members/availability', l["availability"]), '</nav>']
    if s["head"]:
        parts += ['<nav class="member-live-links">', link('/members/head', l["head"]), link('/members/head/exchanges', l["headReviews"]), link('/members/head/reciprocal', l["headObligations"]), '</nav>']
    parts.append(footer)
    return ''.join(parts)


def install(surface, snapshot):
    """Called after the sole successful initial snapshot, before response build."""
    token = uuid4().hex  # Presentation correlation only: no identity or credentials.
    projected, wording = present(snapshot), labels()
    wording['presentationPending'] = L('正在核對最新安排…', 'Checking the latest duties…')
    wording['presentationReady'] = L('已連線', 'Connected')
    surface.props(f'data-member-b-live={token} inert')
    ui.add_head_html('''<style data-member-b-style>
      body {display:grid;grid-template-columns:minmax(0,1fr);align-items:start}
      body > * {grid-area:1 / 1}
      [data-member-b-root],[data-member-b-guidance] {position:relative;z-index:1;background:var(--sy-ground)}
      [data-member-b-live]:not([data-b-visible]) {display:none!important}
      [data-member-b-root] {width:100%;padding:var(--nicegui-default-padding,1rem);min-width:0;min-height:100vh}
      [data-member-b-root] [hidden] {display:none!important}
      .member-b-status {display:grid;margin:8px 0;font-size:.85rem}
      .member-b-status > span {grid-area:1 / 1}
      .member-b-reserve {visibility:hidden}
      [data-member-b-guidance] {max-width:768px;margin:auto;padding:16px}
      [data-member-b-guidance][hidden] {display:none!important}
    </style>''', shared=False)
    recovery = L('即時內容未能啟用。請重新載入或重新登入；沒有更改任何當值。', 'Live content is unavailable. Reload or sign in again; no duties changed.')
    # Match the existing home chrome and content footprint. Callback placeholders
    # are disabled; only already-authorized native navigation works before live.
    action_style = ('min-height:44px;min-width:44px;border-radius:8px;padding:8px 16px;font:inherit;'
                    'color:var(--q-primary);background:transparent;border:')
    action = lambda label, border='0': f'<button type="button" disabled class="member-home-action" style="{action_style}{border}"><div>{text(label)}</div></button>'
    checked = history_time_text(projected['referenceTime'], language=wording['locale']) if projected.get('referenceTime') else wording['unknownTime']
    markup = (f'<aside data-member-b-guidance role="status">{text(recovery)} '
              '<a href="/members">Reload / 重新載入</a> · <a href="/auth/member">Sign in / 登入</a></aside>'
              f'<template id="member-b-template" data-generation="{token}"><div tabindex="-1" lang="{L("zh-Hant-HK", "en")}" data-member-b-root>'
              '<main class="nicegui-column member-surface member-workbench workbench-controls w-full max-w-3xl mx-auto gap-5 p-4 sm:p-6" style="min-width:0;padding-bottom:max(32px,env(safe-area-inset-bottom))">'
              '<div class="text-sm">服事經緯 · Service Weave</div>' + action(L('English', '中文')) +
              f'<div class="text-2xl font-semibold" role="heading" aria-level="1">{text(L("我的當值", "My duties"))}</div>'
              '<div class="nicegui-row row w-full gap-3 items-center">' + link('/members/help', L('使用說明', 'Help'), classes='min-h-11') +
              f'<a class="min-h-11" href="/auth/member/help">{text(L("登入協助", "Sign-in help"))}</a>' + action(L('登出', 'Sign out'), '1px solid currentColor') + '</div>'
              '<section class="member-live w-full"><div class="member-live-toolbar">'
              f'<button type="button" disabled>{text(wording["homeRefresh"])}</button><span class="member-live-muted">{text(wording["homeChecked"])} · {text(checked)}</span></div>'
              f'<div class="member-b-status" role="status"><span data-b-pending>{text(wording["presentationPending"])}</span><span class="member-b-reserve" aria-hidden="true">{text(wording["presentationReady"])}</span></div>'
              + render(projected, wording, shell_navigation=getattr(surface, '_trial_navigation_enabled', False)) + '</section></main></div></template>')
    guard = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
    ui.add_body_html(markup + '<script data-member-b-guard>' + guard + '</script>', shared=False)
    return {"presentation": token, "projected": projected, "wording": wording}
