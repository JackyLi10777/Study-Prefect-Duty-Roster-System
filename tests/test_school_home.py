"""Test the real route with synthetic grants before the optional UI runtime is installed."""
import ast
import asyncio
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qsl, urlencode
from uuid import uuid4

import pytest


@pytest.fixture
def enter(monkeypatch):
    from nicegui_app.ui import member_live

    # Load the real route and selected-roster reader without registering a page.
    monkeypatch.setattr(member_live, 'run', SimpleNamespace(io_bound=AsyncMock(
        side_effect=lambda fn, *args: fn(*args))))
    path = Path(__file__).resolve().parents[1] / 'nicegui_app/ui/page_routes/members.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    route = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                 and node.name == 'member_home')
    route.decorator_list = []
    activation = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                      and node.name == 'render_member_activation')
    ui, portal = Mock(), Mock()
    ui.links = {}

    def link(label, href):
        control = Mock()
        control.props.return_value = control.classes.return_value = control
        ui.links[label] = (href, control)
        return control

    ui.link.side_effect = link
    context = SimpleNamespace(principal=SimpleNamespace(mode='member'))
    live = SimpleNamespace(MemberLive=Mock(), load_member_home=AsyncMock(wraps=member_live.load_member_home))
    modules = {
        'nicegui_app.services.member_portal': SimpleNamespace(activation_review=Mock()),
        'nicegui_app.ui.member_live': live,
        'nicegui_app.ui.member_workbench': SimpleNamespace(member_chrome=Mock()),
        'nicegui_app.ui': SimpleNamespace(member_initial=SimpleNamespace(enabled=lambda: False)),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    env = dict(ui=ui, urlencode=urlencode, L=lambda zh, en: en, _member_home_support=Mock(),
               date_range_text=lambda start, end: f'{start} – {end}',
               _surface=lambda *a, **kw: nullcontext(Mock(is_deleted=False, _trial_navigation_enabled=True)),
               current_page_context=lambda: context, AccessMode=SimpleNamespace(MEMBER='member'),
               get_member_portal=lambda: portal, run=Mock(io_bound=AsyncMock(side_effect=lambda fn: fn())),
               MemberMutation=Mock(), _activation_receipt_matches=Mock(), uuid4=uuid4, toggle_locale=Mock())
    exec(compile(ast.Module(body=[activation, route], type_ignores=[]), str(path), 'exec'), env)

    def visit(query, **status):
        pairs = parse_qsl(query, keep_blank_values=True)
        ui.context.client.request.query_params = SimpleNamespace(
            multi_items=lambda: pairs, getlist=lambda key: [v for k, v in pairs if k == key])
        portal.status.return_value = status
        portal.home_snapshot.return_value = portal.home_revision.return_value = {'readVersion': 1}
        portal.home_with_notice.return_value = ({'readVersion': 1}, {'status': 'empty'})
        asyncio.run(env['member_home']())
        return ui, portal

    return visit


@pytest.mark.parametrize('status, destination', [
    (dict(status='active', head=True), '/members/head'),
    (dict(status='reader'), '/members/rosters'),
])
def test_school_home_uses_current_grant(enter, status, destination):
    ui, portal = enter('start=1', **status)
    ui.run_javascript.assert_called_once_with(f"window.location.replace('{destination}')")
    portal.home_snapshot.assert_not_called()


@pytest.mark.parametrize('reader', [True, False])
def test_first_sign_in_keeps_the_selected_roster(enter, reader):
    query = 'publication=ROSTER-' + '1' * 32
    ui, portal = enter(query, status='eligible', readerPreparation=reader)
    for caption in ('View this roster', 'Check details again'):
        href, link = ui.links[caption]
        assert href == '/members?' + query
        link.set_visibility.assert_called_once_with(False)
    portal.activate.assert_not_called()


@pytest.mark.parametrize('value, expected', [
    ('ROSTER-' + '2' * 32, 'ROSTER-' + '2' * 32),
    ('', ''),
    ('a&publication=b', ''),
    ('a%27%23', 'a%27%23'),
])
def test_reader_share_selects_one_roster_instead_of_the_latest(enter, value, expected):
    ui, portal = enter('publication=' + value, status='reader')
    ui.run_javascript.assert_called_once_with(f"window.location.replace('/members/rosters?identity={expected}')")
    portal.home_snapshot.assert_not_called()


def test_empty_inactive_home_keeps_notifications_and_restores_outstanding_requests(monkeypatch):
    from nicegui_app.ui import i18n, member_initial, member_live

    monkeypatch.setattr(i18n, 'preference_get', lambda key, default: 'en')
    snapshot = dict(name='Synthetic', membershipActive=False, head=False, ownDuties=[],
                    requests=[], unreadCount=1, referenceTime=None, latestPublishedRoster=None,
                    blockers=[{'code': 'MEMBERSHIP_INACTIVE'}, {'code': 'EXCHANGE_POLICY_REQUIRED'}])
    labels = member_live.labels()
    expired = member_initial.render(member_live.present(snapshot), labels)
    assert 'no active team membership' in expired and '/members/notifications' in expired
    assert 'data-b-duty-heading' not in expired and labels['policy'] not in expired
    waiting = member_live.present(dict(snapshot, joiningOn='2027-09-01'))
    assert 'You join the team on' in member_initial.render(waiting, labels)
    request = dict(id='sample', type='exchange', status='WAITING_RECIPIENT', role='recipient',
                   href='/members/exchanges/sample')
    history = member_live.present(dict(snapshot, requests=[request]))
    assert request['href'] in member_initial.render(history, labels)


def test_initial_roster_shares_only_identical_service_times(monkeypatch):
    from nicegui_app.ui import i18n, member_initial, member_live

    monkeypatch.setattr(i18n, 'preference_get', lambda key, default: 'en')
    row = dict(post='custom', displayLabel='Hall & Chapel', seatIndex=1, serviceStart='15:40', serviceEnd='17:00')
    roster = dict(dates=['2026-12-31'], version=1, rows=[row, dict(row, seatIndex=2)], cells=[])
    snapshot = dict(name='Synthetic', membershipActive=True, head=False, ownDuties=[], blockers=[], posts={},
                    referenceTime='2026-12-31T13:30:00+08:00', latestPublishedRoster=roster,
                    requests=[], unreadCount=0, requestLabels={})
    initial = member_initial.render(snapshot, member_live.labels())
    assert 'data-day="2026-12-31"' in initial
    assert 'Hall &amp; Chapel' in initial and initial.count('15:40–17:00') == 1
    roster['rows'][1]['serviceStart'] = '16:00'
    changed = member_initial.render(snapshot, member_live.labels())
    assert 'member-roster-time' not in changed
    assert '15:40–17:00' in changed and '16:00–17:00' in changed

    roster['cells'] = [dict(date='2026-12-31', post='custom', seatIndex=i, state='day_closed') for i in (1, 2)]
    closed = member_initial.render(snapshot, member_live.labels())
    assert 'Thursday 31/12<br>Closed all day</th>' in closed
    assert '15:40–17:00' not in closed and '16:00–17:00' not in closed


def test_member_stays_on_duties(enter):
    ui, portal = enter('start=1', status='active', head=False)
    ui.run_javascript.assert_called_once_with("history.replaceState(history.state, '', '/members')")
    portal.home_snapshot.assert_called_once()


@pytest.mark.parametrize('query', ['', 'start=1&start=1', 'publication=example', 'start=1&publication=example'])
def test_head_personal_duties_and_publication_links(enter, query):
    ui, portal = enter(query, status='active', head=True)
    ui.run_javascript.assert_not_called()
    portal.home_snapshot.assert_called_once()
    if 'publication' in query:
        sys.modules['nicegui_app.ui.member_live'].load_member_home.assert_awaited_once_with(portal, 'example')
    portal.home_with_notice.assert_not_called()


def test_member_opens_selected_roster_with_home(enter):
    selected = 'ROSTER-' + '1' * 32
    _, portal = enter('publication=' + selected, status='active', head=False)
    portal.home_with_notice.assert_called_once_with(selected)
    portal.home_snapshot.assert_not_called()
    portal.home_revision.assert_called_once_with()


@pytest.mark.parametrize('query, reader, target', [
    ('start=1', False, '/members?start=1'),
    ('', False, '/members'),
    ('start=1', True, '/members/rosters'),
])
def test_activation_keeps_its_return_intent(enter, query, reader, target):
    ui, portal = enter(query, status='eligible', readerPreparation=reader)
    ui.run_javascript.assert_not_called()
    label = 'View published rosters' if reader else 'Go to home page' if query else 'View my duties'
    href, destination = ui.links[label]
    assert href == target
    destination.set_visibility.assert_called_once_with(False)
    retry, review_again = ui.links['Check details again']
    assert retry == '/members'
    review_again.set_visibility.assert_called_once_with(False)
    portal.activate.assert_not_called()


def test_designated_head_returns_through_current_grant_check(enter):
    appointment = dict(name='Test Head', className='4A', start='2026-09-01', end='2027-08-31', active=True)
    ui, portal = enter('', status='eligible', headAppointment=appointment)
    href, destination = ui.links['Go to Head workbench']
    assert href == '/members?start=1'
    destination.set_visibility.assert_called_once_with(False)
    ui.run_javascript.assert_not_called()
    portal.activate.assert_not_called()
