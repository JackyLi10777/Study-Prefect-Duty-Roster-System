"""Exercise the membership page callbacks without a server or a database."""
import ast
import asyncio
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest


@pytest.fixture
def page():
    path = Path(__file__).resolve().parents[1] / 'nicegui_app/ui/page_routes/team_memberships.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    route = next(node for node in tree.body if getattr(node, 'name', '') == 'membership_page')
    names = {'changed', 'refresh_history', 'preview', 'blocker_label'}
    functions = [node for node in tree.body + list(ast.walk(route)) if getattr(node, 'name', '') in names]
    shared = ast.parse((path.parents[1] / 'member_surface.py').read_text(encoding='utf-8'))
    functions.append(next(node for node in shared.body if getattr(node, 'name', '') == 'recheck_access'))
    mutation = Mock()
    mutation.blocked.return_value = mutation.unresolved.return_value = False
    env = dict(ui=Mock(), mutation=mutation, service=Mock(), evidence=MagicMock(), history=MagicMock(),
               person=SimpleNamespace(value='A'), classification_selector=[None],
               state=dict(people={'A': dict(version=1)}, generation=0, busy=False, review=None),
               run=SimpleNamespace(io_bound=AsyncMock(side_effect=lambda read: read())),
               values=Mock(), classification_busy=lambda: False, confirmation=Mock(), submit=Mock(),
               L=lambda zh, en: zh, date=date, timedelta=timedelta, uuid4=uuid4,
               date_range_text=Mock(return_value='period'), _person_label=lambda row: row['name'],
               role=SimpleNamespace(options={'study_prefect': 'Study Prefect'}))
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(path), 'exec'), env)
    env['service'].recheck_head_access.return_value = True
    return SimpleNamespace(**env)


@pytest.mark.parametrize('reselected', [False, True])
def test_history_survives_form_edits_but_rejects_an_older_selection(page, reselected):
    async def scenario():
        pending = asyncio.get_running_loop().create_future()

        async def read_history(read):
            return read() if read is page.service.recheck_head_access else await pending

        page.run.io_bound.side_effect = read_history
        loading = asyncio.create_task(page.refresh_history('A'))
        await asyncio.sleep(0)
        page.changed()
        if reselected:
            page.state.update(personGeneration=2)
        pending.set_result([dict(year_start=2027, starts_on='2027-09-01', ends_before='2028-09-01',
                                 class_name='5B', membership_id='M')])
        await loading
        if reselected:
            page.ui.select.assert_not_called()
        else:
            page.ui.select.assert_called_once()
            page.date_range_text.assert_called_once_with('2027-09-01', date(2028, 8, 31))
        page.mutation.note.assert_not_called()

    asyncio.run(scenario())


def test_only_an_unblocked_current_review_shows_confirmation(page):
    proposed = dict(startsOn='2027-09-01', endsBefore='2028-09-01', roleCode='study_prefect',
                    className='5B', selectDirectory=False)
    page.values.return_value = proposed
    result = dict(personId='A', personVersion=1, values=proposed, name='A', systemAdministrator=False,
                  effectiveAvailableDays=[], blockers=['membership_dates_overlap'])
    page.service.preview.return_value = result
    asyncio.run(page.preview())
    assert page.state['review'] is None
    page.submit.set_visibility.assert_called_once_with(False)
    result['blockers'] = []
    asyncio.run(page.preview())
    assert page.state['review'] == result
    page.submit.set_visibility.assert_called_with(True)
    page.confirmation.set_visibility.assert_called_with(True)
    page.changed()
    assert page.state['review'] is None and page.state['command'] is None
    page.submit.set_visibility.assert_called_with(False)
    page.confirmation.set_visibility.assert_called_with(False)


def test_expired_term_clears_the_page_before_history_appears(page):
    page.service.profiles.return_value = [dict(year_start=2027, starts_on='2027-09-01', ends_before='2028-09-01',
                                               class_name='5B', membership_id='M')]
    page.service.recheck_head_access.side_effect = PermissionError('Term ended')
    asyncio.run(page.refresh_history('A'))
    page.service.profiles.assert_called_once_with('A')
    page.mutation.deny.assert_called_once_with()
    page.ui.select.assert_not_called()
    page.date_range_text.assert_not_called()
