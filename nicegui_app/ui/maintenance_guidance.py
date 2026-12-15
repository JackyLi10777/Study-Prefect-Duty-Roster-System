"""Operator guidance projected from the existing backup-overview capability."""
from nicegui_app.ui.member_surface import L


def maintenance_guidance(overview, *, guest=False):
    status = overview.get('status') if isinstance(overview, dict) else None
    supported = status.get('manualSnapshotSupported') if isinstance(status, dict) else None
    if type(supported) is not bool or guest and supported is not True:
        annual = L(
            '先核對名冊、週表及公平帳本，再到「設定與維護 → 備份與復原」核對目前能力、證據時間及既有副本。目前未能確認一般手動快照是否可用；不要假設可建立或已有備份。新學年隊籍由具權限的 Head 或 System Administrator 按原流程逐一確認，不以封存全體名冊代替。',
            'Review the directory, rosters and fairness ledger, then check current capabilities, evidence time and existing copies in Settings and maintenance → Backup and recovery. General manual snapshot support is unconfirmed; do not assume a snapshot can be created or already exists. An authorized Head or System Administrator confirms new-year memberships through the existing individual workflow, not a bulk archive.')
        backup = L(
            '先核對原操作結果及 OP／REQ 編號，不重做原操作。到「設定與維護 → 備份與復原」核對目前能力、備份義務及保護狀態；目前能力未知，不能假設建立新快照可用或已解除保護。',
            'Reconcile the original result and OP/REQ reference without repeating the operation. Check capabilities, backup obligations and protection state in Settings and maintenance → Backup and recovery. Capabilities are unknown; do not assume a new snapshot is available or protection is resolved.')
        restore = L(
            '到「設定與維護 → 備份與復原」重新核對既有副本及限制。只有原復原流程核對通過的副本才可選用；目前不能確認手動建立能力。沒有可用副本或仍被保護時，保留支援編號交受控維護處理。',
            'Recheck existing copies and restrictions in Settings and maintenance → Backup and recovery. Select only a copy accepted by the existing restore review. Manual creation is unconfirmed. If none is usable or protection remains, retain the support reference for controlled maintenance.')
        step = L('4. 請舊站保管人到「備份與復原」核對備份狀態。如未能確認有可用副本，請先跟進。',
                 '4. Ask the current site’s custodian to check Backup and recovery and follow up if no usable copy can be confirmed.')
    elif guest:
        annual = L(
            '這是隔離示範：核對虛構名冊及週表後，可到「設定與維護 → 備份與復原」建立演練記憶體檢查點，再練習原有復原或交接下載。檢查點只在目前工作區記憶體內，不是磁碟備份，也不能證明正式交接、離機保存或還原保障；重設或到期可使它失效。',
            'This is an isolated demo. Review the fictional directory and rosters, then create a demo memory checkpoint in Settings and maintenance → Backup and recovery to practise the existing restore or handover download. It exists only in this workspace memory, not on disk, and proves no formal handover, off-device copy or recovery protection. Reset or expiry can invalidate it.')
        backup = L(
            '先核對本次演練結果，不重做原操作。「設定與維護 → 備份與復原」只可建立演練記憶體檢查點；它不是正式快照或磁碟備份。',
            'Review the demo result without repeating the original operation. Settings and maintenance → Backup and recovery creates only a demo memory checkpoint, not an official snapshot or disk backup.')
        restore = L(
            '到「設定與維護 → 備份與復原」核對目前工作區的記憶體檢查點；沒有時可明確建立演練檢查點，再走原有核對及確認。這只還原示範記憶體，不是正式資料庫復原。',
            'Review this workspace memory checkpoint in Settings and maintenance → Backup and recovery. If missing, explicitly create a demo checkpoint, then use the existing review and confirmation. This restores demo memory, not an official database.')
        step = L('4. 演練紀錄只留在記憶體，不能用來復原舊站。舊站備份由校方指定人員保管。',
                 '4. Practice checkpoints stay in memory and cannot restore the old site. The school’s custodian keeps the current site’s backups.')
    elif supported:
        annual = L(
            '先核對名冊、週表及公平帳本，再到「設定與維護 → 備份與復原」重新核對證據時間。現行政策支援一般手動快照；需要時明確建立並驗證，已有可用副本才可下載交接包，受控復原仍須原有核對。新學年隊籍由具權限的 Head 或 System Administrator 按原流程確認；舊名冊封存另受前後備份及保留可用 Head 等原限制，不能當成一般年度沿用。',
            'Review the directory, rosters and fairness ledger, then recheck evidence time in Settings and maintenance → Backup and recovery. The current policy supports general manual snapshots: explicitly create and verify one when needed. A handover package requires an existing usable copy, and managed restore retains its original review. An authorized Head or System Administrator confirms new-year memberships through the existing workflow. Legacy archive separately requires its original pre/post backups and usable-Head protection; it is not ordinary annual carry-forward.')
        backup = L(
            '先核對已保存資料及原 OP／REQ 編號，不重做原操作。現行政策支援一般手動快照：到「設定與維護 → 備份與復原」建立已驗證備份並核對原義務。若仍有備份待補或復原鎖，保留畫面交受控維護處理，不把建立按鈕當作已修復證明。',
            'Verify the saved data and original OP/REQ reference without repeating the operation. The current policy supports general manual snapshots: create a verified backup in Settings and maintenance → Backup and recovery and reconcile the original obligation. If a backup obligation or recovery lock remains, retain the screen for controlled maintenance; a create button is not proof of repair.')
        restore = L(
            '先到「設定與維護 → 備份與復原」核對所需還原時點的既有副本。還原過往狀態必須有該目標的有效副本；缺少時停止，不能宣稱可還原。現行政策容許另外明確建立已驗證備份，但新建只保存當前狀態，不能重建遺失的歷史資料，也不能取代目標副本。選定所需副本後，仍須通過原核對並再次確認復原。未通過或仍受鎖定時保留支援編號。',
            'Review an existing copy for the intended restore point in Settings and maintenance → Backup and recovery. Restoring a past state requires its valid target copy; stop if it is missing and do not claim recovery is available. The current policy separately permits explicit verified-backup creation, but a new backup saves only the current state. It cannot reconstruct lost historical data or replace the target copy. Select the required copy, pass the original review and confirm restore. Retain the support reference if verification or protection prevents it.')
        step = L('4. 舊站保管人可按需要建立備份。請在「備份與復原」核對時間及副本，並依校方規定加密離機保存。',
                 '4. The custodian can create a backup if needed. Verify its date and contents in Backup and recovery, then store an encrypted copy off the device under school policy.')
    else:
        annual = L(
            '先核對名冊、週表及公平帳本，再到「設定與維護 → 備份與復原」核對證據時間與既有副本。現行政策不提供一般手動快照或全體名冊封存；有可用副本才可核對、下載交接包及按原流程復原。即使日常操作毋須備份，復原時仍須有已驗證的副本。新學年隊籍由具權限的 Head 或 System Administrator 在「新學年隊籍」逐一確認，沿用有證據的已確認可當值日。',
            'Review the directory, rosters and fairness ledger, then check evidence time and existing copies in Settings and maintenance → Backup and recovery. The current policy offers neither general manual snapshots nor bulk directory archive. A usable existing copy is required for review, handover download and the original restore workflow. Even when routine changes need no backup, recovery still requires a verified copy. An authorized Head or System Administrator confirms individual new-year memberships and carries forward proven confirmed availability.')
        backup = L(
            '先核對已保存資料及原 OP／REQ 編號，不重做原操作。現行政策不提供一般手動快照；到「設定與維護 → 備份與復原」核對既有副本及保護狀態。舊 v1 備份義務及復原鎖仍須受控處理，不能以日常 not_required 視為已補妥。',
            'Verify the saved data and original OP/REQ reference without repeating the operation. The current policy provides no general manual snapshots. Check existing copies and protection in Settings and maintenance → Backup and recovery. Legacy v1 backup obligations and recovery locks still require controlled resolution; ordinary not_required does not settle them.')
        restore = L(
            '到「設定與維護 → 備份與復原」重新核對已有副本，再按原流程選定及確認。現行政策沒有一般手動建立按鈕；沒有可用副本或仍受保護時，保留支援編號交受控維護處理，不另用其他用途建立快照放行。',
            'Recheck existing copies in Settings and maintenance → Backup and recovery, then select and confirm through the original workflow. The current policy has no general manual-create action. If no copy is usable or protection remains, retain the support reference for controlled maintenance; do not substitute another snapshot purpose to proceed.')
        step = L('4. 請舊站保管人到「備份與復原」核對副本及日期。此站不提供一般手動快照。如未有可用副本，請聯絡維護人員。',
                 '4. Ask the current site’s custodian to check the copy and date in Backup and recovery. Routine manual snapshots are unavailable here. Contact support if there is no usable copy.')
    return {'guide_annual_handover_body': annual, 'guide_issue_backup_next': backup,
            'guide_issue_restore_next': restore, 'handover_step_four': step}
