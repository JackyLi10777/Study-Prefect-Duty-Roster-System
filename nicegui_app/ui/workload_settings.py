"""Shared wording and input feedback for ordinary duty workload points."""
from nicegui_app.ui.roster_ui_common import L
from roster_core.ordinary_fairness import ordinary_duty_weight


def workload_label():
    return L('每次當值分值', 'Duty workload points')


def workload_hint(business):
    default = f'{ordinary_duty_weight(business):g}'
    return L(f'留空沿用 {default} 分。只影響排班工作量計分，不會改變服務分鐘。',
             f'Leave blank for {default} points. Used to balance workload; service minutes stay unchanged.')


def workload_validation(value):
    from nicegui_app.services.policy_form import parse_workload_weight
    try:
        parse_workload_weight(value)
    except (ValueError, TypeError):
        return L('請填寫 0.25 至 4，並以 0.25 遞增；留空可沿用預設分值。',
                 'Enter 0.25 to 4 in steps of 0.25, or leave blank for the default.')
    return None
