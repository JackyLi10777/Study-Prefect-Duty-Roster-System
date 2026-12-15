"""Registration previews must be cleared when Head access expires."""
import ast
from pathlib import Path
from unittest.mock import Mock


def test_loss_of_access_disposes_list_and_questionnaire_together():
    path = Path(__file__).resolve().parents[1] / 'nicegui_app/ui/page_routes/member_availability_collection.py'
    route = next(n for n in ast.parse(path.read_text(encoding='utf8')).body
                 if getattr(n, 'name', '') == 'head_collection_page')
    callback = next(n for n in ast.walk(route) if isinstance(n, ast.FunctionDef) and n.name == 'invalidate')
    state = dict(denied=False, generation=0, applicationIntent=object(), changeIntent=object(),
                 changeDialog=None, applicationDialog=None)
    env = {name: Mock() for name in ('clear_registration', 'clear_suggestions', 'rows', 'pager', 'details',
                                     'application_controls', 'change_recovery', 'summary', 'status',
                                     'tools', 'filters', 'progress')}
    env.update(state=state, L=lambda zh, en: en)
    exec(compile(ast.Module(body=[callback], type_ignores=[]), str(path), 'exec'), env)
    env['invalidate']()
    env['invalidate']()
    assert state['denied'] and state['generation'] == 1
    assert state['applicationIntent'] is state['changeIntent'] is None
    env['clear_registration'].assert_called_once_with()
    env['clear_suggestions'].assert_called_once_with()
    env['rows'].clear.assert_called_once_with()
    env['tools'].clear.assert_called_once_with()
    env['filters'].clear.assert_called_once_with()
    env['progress'].set_visibility.assert_called_once_with(True)
