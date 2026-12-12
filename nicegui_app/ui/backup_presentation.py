"""Policy-aware copy; never infer pending from an unknown receipt state."""
from roster_core.command_backup_policy import receipt_backup_valid
from nicegui_app.ui.member_surface import L


def backup_label(receipt, verified, pending):
    if not receipt_backup_valid(receipt):
        raise ValueError("The receipt has no valid backup policy disposition.")
    if receipt['backupStatus'] == 'not_required':
        return L('不另建備份', 'No additional backup required')
    return verified if receipt['backupStatus'] == 'verified' else pending
