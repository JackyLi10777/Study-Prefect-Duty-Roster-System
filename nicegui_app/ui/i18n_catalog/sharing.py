"""Bilingual copy for deliberate, read-only roster sharing."""

MESSAGES = {
    "access_link_error": {"zh-HK": "未能確認連結是否已撤銷。請查看待撤銷的連結，或再查閱有效連結。", "en": "We could not confirm revocation. Check the pending links or reload active links."},
    "access_link_created": {"zh-HK": "建立時間：{value}", "en": "Created: {value}"},
    "access_copy_done": {"zh-HK": "已複製", "en": "Copied"},
    "access_copy_host": {"zh-HK": "複製本機網址", "en": "Copy local address"},
    "access_host_maintenance": {"zh-HK": "主機維護", "en": "Host maintenance"},
    "access_share_from_roster": {"zh-HK": "在已發布的常規週表建立連結。CP Test Revision 及自訂更表可下載檔案。", "en": "Create a link from a published regular roster. Download a file for CP Test Revision or a custom roster."},
    "access_open_rosters": {"zh-HK": "開啟更表紀錄", "en": "Open roster history"},
    "access_summary_title": {"zh-HK": "登入狀態", "en": "Sign-in status"},
    "access_summary_identity": {"zh-HK": "身分", "en": "Role"},
    "access_summary_session": {"zh-HK": "登入有效至", "en": "Signed in until"},
    "access_summary_security": {"zh-HK": "登入帳戶", "en": "Signed-in account"},
    "access_technical_controls": {"zh-HK": "網站入口與更表連結", "en": "Website and roster links"},
    "access_control": {
        "zh-HK": "存取控制台",
        "en": "Access control",
    },
    "access_operator_title": {
        "zh-HK": "網站入口",
        "en": "Website address",
    },
    "access_operator_body": {
        "zh-HK": "獲授權人員在同一個網站管理更表。使用 Cloudflare Access 時，請以已登記的帳戶登入。",
        "en": "Authorised users manage rosters on the same website. If prompted by Cloudflare Access, use your registered account.",
    },
    "access_operator_remote": {
        "zh-HK": "主機檢查用網址",
        "en": "Address for host checks",
    },
    "access_operator_warp_note": {
        "zh-HK": "只可在運行網站的電腦開啟。",
        "en": "This address works only on the computer running the website.",
    },
    "access_viewer_title": {
        "zh-HK": "只讀更表連結",
        "en": "Read-only roster links",
    },
    "access_viewer_body": {
        "zh-HK": "任何持有完整連結的人都可查看該份更表，毋須登入。",
        "en": "Anyone with the full link can view that roster without signing in.",
    },
    "access_admin_mode": {
        "zh-HK": "管理員模式",
        "en": "Administrator mode",
    },
    "access_admin_signed_in": {
        "zh-HK": "已安全登入",
        "en": "Securely signed in",
    },
    "access_admin_logout": {
        "zh-HK": "登出",
        "en": "Sign out",
    },
    "access_guest_mode": {
        "zh-HK": "演示模式",
        "en": "Demo mode",
    },
    "access_guest_signed_in": {
        "zh-HK": "演示模式",
        "en": "Demo mode",
    },
    "access_guest_mode_body": {
        "zh-HK": "姓名均屬虛構。改動只供今次試用，不會寫入正式紀錄或對外傳送。",
        "en": "Names are fictional. Changes stay in this demo, separate from school records and external services.",
    },
    "access_restricted_title": {
        "zh-HK": "演示模式未開放此功能",
        "en": "Unavailable in demo mode",
    },
    "access_restricted_body": {
        "zh-HK": "你可以用示例名單練習排更。上載檔案、對外分享及更改正式資料須使用獲授權的帳戶。",
        "en": "You can practise with the sample roster. Uploads, external sharing and changes to school records require an authorised account.",
    },
    "access_select_roster": {
        "zh-HK": "選擇已發布週表",
        "en": "Choose a published roster",
    },
    "access_no_published_roster": {
        "zh-HK": "尚未有已發布週表；先生成、核對及發布，才可建立 Viewer 連結。",
        "en": "There is no published roster yet. Generate, review, and publish one before creating a Viewer link.",
    },
    "access_manage_links": {
        "zh-HK": "查看有效連結",
        "en": "Show active links",
    },
    "access_open_console": {
        "zh-HK": "開啟存取控制台",
        "en": "Open access control",
    },
    "access_week_label": {
        "zh-HK": "當值週由 {value} 開始",
        "en": "Week starting {value}",
    },
    "access_copy_address": {
        "zh-HK": "複製網址",
        "en": "Copy address",
    },
    "public_share_title": {
        "zh-HK": "瀏覽器直達查看連結",
        "en": "Browser-direct viewing link",
    },
    "public_share_intro": {
        "zh-HK": "為已發布值班表建立一條只讀連結。收件者直接在瀏覽器開啟即可，不會進入名單、請假、公平帳本、備份或設定。",
        "en": "Create a read-only link for this published roster. Recipients open it directly in a browser and cannot enter the directory, leave records, fairness ledger, backups, or settings.",
    },
    "public_share_not_configured": {
        "zh-HK": "此網站未啟用公開閱表連結。",
        "en": "Public roster links are turned off on this site.",
    },
    "public_share_create": {
        "zh-HK": "建立唯讀查看連結",
        "en": "Create read-only viewing link",
    },
    "public_share_no_services": {
        "zh-HK": "這個發布版本沒有列入對外分享的崗位。可在學年規則調整日後更表的分享範圍。",
        "en": "This published version has no duties included for public sharing. Set visibility for future rosters in the school-year rules.",
    },
    "public_share_confirm_title": {
        "zh-HK": "確認建立對外查看連結",
        "en": "Confirm external viewing link",
    },
    "public_share_confirm_body": {
        "zh-HK": "連結只顯示發布版本中列入對外分享的崗位、日期、當值時間及中文姓名；不包含請假原因、班別、角色、公平點數、審計、備份或日誌。任何取得完整連結的人都可在到期或撤銷前查看。",
        "en": "The link shows the duty posts, dates, duty times and Chinese names included for public sharing in the published version. It excludes leave reasons, classes, roles, fairness points, audit records, backups and logs. Anyone with the complete link can view it until it expires or is revoked.",
    },
    "public_share_confirm_action": {
        "zh-HK": "確認並建立連結",
        "en": "Confirm and create link",
    },
    "public_share_progress_title": {
        "zh-HK": "正在建立安全查看連結",
        "en": "Creating secure viewing link",
    },
    "public_share_progress_working": {
        "zh-HK": "正在本機整理及加密已發布值班表，然後傳送密文。",
        "en": "Preparing and encrypting the published roster locally, then sending ciphertext.",
    },
    "public_share_manage_progress_title": {
        "zh-HK": "正在載入查看權限",
        "en": "Loading viewing access",
    },
    "public_share_manage_progress_working": {
        "zh-HK": "正在核對目前有效及可撤銷的唯讀連結。",
        "en": "Checking the currently active and revocable read-only links.",
    },
    "public_share_revoke_progress_title": {
        "zh-HK": "正在撤銷查看連結",
        "en": "Revoking viewing link",
    },
    "public_share_revoke_progress_working": {
        "zh-HK": "正在移除這條唯讀連結的雲端密文。",
        "en": "Removing this read-only link's encrypted cloud record.",
    },
    "public_share_created_title": {
        "zh-HK": "查看連結已建立",
        "en": "Viewing link created",
    },
    "public_share_created_body": {
        "zh-HK": "請現在複製連結；解密鑰匙只存在於完整連結，系統不會另行保存或再次顯示。",
        "en": "Copy the link now. Its decryption key exists only in the complete link and is not stored or shown again by the system.",
    },
    "public_share_link_label": {
        "zh-HK": "唯讀查看連結",
        "en": "Read-only viewing link",
    },
    "public_share_copy": {
        "zh-HK": "複製連結",
        "en": "Copy link",
    },
    "public_share_copied": {
        "zh-HK": "連結已複製。",
        "en": "Link copied.",
    },
    "public_share_expiry": {
        "zh-HK": "到期時間：{value}",
        "en": "Expires: {value}",
    },
    "public_share_active_title": {
        "zh-HK": "有效連結",
        "en": "Active links",
    },
    "public_share_active_empty": {
        "zh-HK": "目前沒有有效連結。",
        "en": "There are no active links.",
    },
    "public_share_pending_title": {
        "zh-HK": "待撤銷的連結（{count}）",
        "en": "Links awaiting revocation ({count})",
    },
    "public_share_pending_body": {
        "zh-HK": "重試只會撤銷舊連結，毋須重新提交更表。",
        "en": "Retry only revokes the old links. You do not need to resubmit the roster change.",
    },
    "access_retry_again": {
        "zh-HK": "仍未能撤銷這些連結。請稍後再試，毋須重新提交更表。",
        "en": "These links are still pending. Try again later. You do not need to resubmit the roster.",
    },
    "public_share_pending_retry": {
        "zh-HK": "重試撤銷連結",
        "en": "Retry revocation",
    },
    "public_share_pending_check_failed": {
        "zh-HK": "未能確認舊連結是否已撤銷。請在「存取控制台」查看最新狀態，毋須重新提交更表。",
        "en": "We could not confirm which links were revoked. Check Access control before retrying. You do not need to resubmit the roster change.",
    },
    "public_share_pending_cleared": {
        "zh-HK": "舊連結已撤銷。",
        "en": "Old links revoked.",
    },
    "public_share_pending_partial": {
        "zh-HK": "仍有 {count} 條舊連結待撤銷。請在「存取控制台」重試，毋須重新提交更表。",
        "en": "Links still awaiting revocation: {count}. Retry in Access control. You do not need to resubmit the roster change.",
    },
    "public_share_revoke": {
        "zh-HK": "撤銷",
        "en": "Revoke",
    },
    "public_share_revoke_confirm_title": {
        "zh-HK": "撤銷這條查看連結？",
        "en": "Revoke this viewing link?",
    },
    "public_share_revoke_confirm_body": {
        "zh-HK": "撤銷後，任何人都無法再用這條連結查看更表。更改可能需時約一分鐘才生效。",
        "en": "The link will stop opening the roster for everyone. This may take about a minute.",
    },
    "public_share_revoked": {
        "zh-HK": "更表連結已撤銷。",
        "en": "Roster link revoked.",
    },
    "public_share_error": {
        "zh-HK": "未能完成連結操作。已發布的更表維持不變。",
        "en": "The viewing-link operation could not be completed. The official roster was not changed.",
    },
}
