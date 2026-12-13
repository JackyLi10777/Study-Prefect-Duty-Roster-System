"""Current reader-facing help. Source-owned bilingual text, not historical evidence.

Each topic keeps prerequisites, exact controls, outcome and recovery together.
Screenshots supplement these instructions; no live-provider verification implied.
"""

ILLUSTRATIONS = {
    "quick-start": ("home-help", ("先看下一次當值時間。要跟進申請，選「調更申請與回覆」。", "Check your next duty. Select Duty change requests and replies to follow up on a request.")),
    "roster": ("home-help", ("核對日期及版本後，按「查看全隊常規更表」。", "Check the dates and version, then select View the team's weekly roster.")),
    "exchange": ("exchange-start", ("選「對方當值（必選）」並填寫調更原因，再按「核對調更提案」。", "Choose Counterpart duty (required), enter a reason and select Review exchange proposal.")),
    "respond": ("recipient-help", ("核對安排並勾選確認，再按「同意互調」或「不同意」。圖中尚未勾選。", "Review the proposal and tick the confirmation box before choosing Accept exchange or Decline. The example is unchecked.")),
    "reminder": ("request-help", ("按「用 WhatsApp 提醒」核對收件人和訊息。也可按「複製訊息」，貼到 WhatsApp 再傳送。", "Select Remind on WhatsApp to review the recipient and message. You can also select Copy message and paste it into WhatsApp.")),
    "availability": ("availability-help", ("選「請假」，再把「請假範圍」改為「指定時段」。核對哪一更受影響後，按「提交請假申請」。", "Select Request time off and choose Specific time. Review the affected duty, then select Submit time-off request.")),
    "security": ("security-help", ("在「個人設定與登入安全」核對「目前使用的登入」及其驗證狀態。", "Open Personal settings and sign-in security to check the sign-in you are using and its verification status.")),
    "recovery": ("exchange-offline", ("斷線期間不能送出。保持本頁開啟，重連後按「重新核對」，再核對安排並勾選同意。", "Submission is paused while offline. Keep this page open. After reconnecting, select Refresh, check both duties and give consent again.")),
}


ILLUSTRATIONS = {key: (value,) for key, value in ILLUSTRATIONS.items()}
ILLUSTRATIONS.update({
    "return-cover": (
        ("cover-bounded-proposal", ("1. 核對補當值日期、崗位和時段，勾選同意後才按「確認並邀請對方」。圖中尚未送出。", "1. Check the return dates, posts and hours. Tick consent before selecting Confirm and invite counterpart. The example has not been submitted.")),
        ("cover-linked-obligation", ("2. 代崗已生效。替人代崗的一方可按「選一更讓對方接替」，提出補當值日期。", "2. The initial cover has taken effect. Open the same return obligation to see the terms while the return is outstanding.")),
        ("cover-return-awaiting-publication", ("3. 顯示「已同意補當值，待更表發布後生效」時，原有安排維持不變。", "3. The return is approved. It takes effect when Head reviews and publishes the same roster.")),
        ("cover-return-effective", ("4. 「已安排補當值」表示這一更已生效。當值時段結束後才會更新完成狀態。", "4. The return has taken effect and awaits settlement. Check the published record on the same obligation.")),
    ),
    "head": (
        ("head-review", ("1. 「決定原因（選填）」可留空。核對提案並勾選確認後，再按「Head 批准」或「Head 拒絕」。", "1. The decision reason is optional. Review the proposal and tick the confirmation box before choosing Head approve or Head reject.")),
        ("head-approved-pending", ("2. 「已同意，等待套用」表示當值未改變。申請人或對方仍須按「確認更新更表」。", "2. When the status is Agreed, awaiting application, the applicant or counterpart still needs to select Apply to current roster.")),
        ("head-availability-impact", ("3. 在「整組核對：尚未提交」查看所有受影響的更表，確認無誤後按「確認批准並更新更表」。", "3. Check the replacement and version, then select Approve and update roster.")),
    ),
    "system-admin": (
        ("global-waiver-impact", ("1. 按原代崗日期及姓名選擇補當值安排，再按「核對影響」。核對預覽並勾選確認，才可提交行政豁免。原因可選填。", "1. Select the obligation and choose Review impact. Review the preview and tick the confirmation box before submitting the waiver. The reason is optional.")),
        ("global-waiver-recorded", ("2. 收據顯示「行政豁免已記錄」及「不另建備份」。已發布的當值維持原狀。", "2. The waiver receipt shows it has been recorded and no separate backup was created. Published duties remain in place.")),
    ),
})


# Asset, step title, instruction and image alternative, each in zh-HK and English.
GUIDED_STEPS = {
    "head-calendar": (
        ("guide-head-calendar-rules",
         ("先儲存要使用的規則", "Save the rules to use"),
         ("在「崗位與排班規則」完成修改，按「儲存學年規則」，再開啟「規則生效日期」。圖中沒有未儲存修改，所以儲存按鈕停用；日期安排只可選已儲存版本。",
          "Finish editing Posts and scheduling rules, select Save year rules, then Rule effective dates. The example has no unsaved edits, so Save is disabled. Date periods can only use saved versions."),
         ("規則設定底部的儲存學年規則及規則生效日期按鈕。",
          "Save year rules and Rule effective dates in the settings actions.")),
        ("guide-head-calendar-dates",
         ("指定期間與規則版本", "Choose the dates and rule version"),
         ("先選「其餘日期使用的規則」。按「新增期間」後填開始、結束日期及「使用規則」，再按「儲存生效日期」。圖中星期三至五使用 v2，其餘日期用 v1；日期包括首尾兩日，期間不可重疊。完成後按「返回規則設定」，再返回排更。",
          "Choose Rules outside these periods. Use Add period, fill Start date and End date, and select Use rules. Select Save effective dates. This example uses v2 on Wednesday–Friday and v1 otherwise. Both dates are included; periods must not overlap. Choose Back to rule settings, then return to the roster."),
         ("生效日期視窗：基準 v1，12月23日至25日使用 v2，下面有儲存及返回按鈕。",
          "Effective dates: baseline v1 and v2 for 23–25 December, followed by Save and Back controls.")),
        ("guide-head-calendar-review",
         ("核對日期摘要，再生成草稿", "Review the dates before generating"),
         ("返回建立草稿頁，核對星期一、二使用 v1，星期三至五使用 v2。確認符合本週安排後才按「生成草稿」。此步建立草稿，尚未發布。",
          "Back on Create a draft, check that Monday–Tuesday use v1 and Wednesday–Friday use v2. Select Generate draft only after checking this week's arrangement. This creates a draft, not a publication."),
         ("建立草稿頁的分段日期規則摘要，以及生成草稿按鈕。",
          "The date-grouped rule summary and Generate draft button.")),
    ),
    "head-rosters": (
        ("guide-head-draft",
         ("建立並儲存草稿", "Create and save a draft"),
         ("在「排表與發布」開啟已有草稿，或選好週次後按「生成草稿」。編輯後按「儲存修改」；需要立即核對時，可按「儲存並核對發布」。儲存後核對草稿版號及待儲存項目。",
          "In Prepare and publish, open a saved draft or choose a week and select Generate draft. After editing, choose Save changes, or Save and review publication to review now. Check the saved draft version and unsaved count."),
         ("待儲存一項，下面有儲存修改和儲存並核對發布的按鈕。",
          "One unsaved change above the Save changes and Save and review publication buttons.")),
        ("guide-head-publish",
         ("核對並親自發布", "Review and confirm publication"),
         ("從已儲存草稿按「核對並發布」。核對日期、草稿版號及例外。未勾選「我已核對安排及上述例外」時，「確認發布」按鈕會停用。補齊畫面列出的項目並勾選後，按「確認發布」一次。收到正式版號才算發布完成。",
          "Choose Review and publish from the saved draft. Check dates, draft version and exceptions. Publish stays disabled while “I have reviewed the assignments and exceptions” is unchecked. Complete any listed requirements, tick the box, then select Publish once. Check the published version in the receipt."),
         ("發布確認框顯示草稿版號和整表核對項目，確認發布尚未啟用。",
          "Publication confirmation shows the draft version and review checkbox. The final action is still disabled.")),
        ("guide-head-download",
         ("下載這個版本", "Download this version"),
         ("在「已發布更表」選對週次及版本，按「匯出／下載」，選擇格式及款式。PDF 可按「預覽款式」核對實際頁面，再按「下載此 PDF」；其他格式按「下載此版本」。更表預設使用英文；草稿亦可預覽及下載。",
          "In Published rosters, check the week and version, then select Export / download and choose a format and style. For PDF, use Preview style to review the actual pages and Download this PDF to save that file. For other formats, use Download this version. English is the default; saved drafts can also be previewed and downloaded."),
         ("下載視窗顯示週次、正式版號、English 和格式選項。",
          "The export dialog shows the week, published version, English and format options.")),
    ),
    "status": (
        ("guide-member-inbox",
         ("從「我的通知」進入待辦", "Open a task from My notifications"),
         ("選「待處理」，再按通知中的操作，例如「回覆代崗與補當值條件」。在同一分頁處理，完成後可返回原來的清單。",
          "Choose Needs action and use the task link on the notice, such as Respond to cover and return terms. Continue in the same tab to return to this inbox view afterwards."),
         ("已選「待處理」，可在通知下方按「回覆代崗與補當值條件」。",
          "Needs action is selected and the notice has a link to respond to cover and return terms.")),
        ("guide-member-review",
         ("核對提案後才回覆", "Review the proposal before responding"),
         ("核對日期、原安排、建議安排、期限和條件，再回覆是否同意。提交後查看最新狀態。等候審核期間，仍按原更表當值。",
          "Check dates, current and proposed assignments, deadlines and terms for the swap, one-way cover or return duty. Confirm the exact proposal, then choose the applicable accept or decline action. Check the result; a change awaiting review has yet to take effect."),
         ("代崗及補當值申請的確認框，下方可選同意或不同意。",
          "A cover-and-return example with the exact-proposal checkbox and accept or decline actions.")),
        ("guide-member-receipt",
         ("從收據接續", "Continue from the receipt"),
         ("收到已確認的結果後，可按「返回原通知檢視」回到原篩選、排序及頁次。有「處理下一項」時可繼續，系統會重新查找仍可處理的待辦。結果未明或備份待修時，留在原頁處理原操作。",
          "Once the result is confirmed, use Back to this inbox view to keep your filter, sort and page. If Open next task is offered, it checks for another task you can act on. For an unknown outcome or pending backup repair, stay with the original action."),
         ("已確認的拒絕收據，以及返回原通知檢視和處理下一項。",
          "A confirmed decline receipt with Back to this inbox view and Open next task.")),
    ),
}


# key, reader role, (Traditional Chinese title, English title), (ZH text, EN text)
TOPICS = (
    ("quick-start", "member", ("第一次使用：登入與找到工作", "First visit: sign in and find your task"), (
        """**目標：** 成員找到自己的當值和需要回覆的申請。須先有已核對的身份綁定；學校信箱本身不會建立隊籍或 Head 權限。

1. 在「成員登入」按「驗證學校電郵」。學生用 @syss.edu.hk，教職員用 @singyin.edu.hk。若入口尚未啟用，請等候學校通知。
2. 驗證後，只有符合已核對身份及隊籍的人可啟用自己的帳戶。若由調更連結進入，成功登入後會返回該申請；仍須另行核對及同意。
3. 在「我的當值」先看「下一次／進行中的當值」的日期、時段、房間及崗位。
4. 選「調更申請與回覆」查看進度及下一步。

**完成標誌：** 你能指出自己要在哪裏、甚麼時間當值。沒有當值不等於登入失敗。

**遇到問題：** 選「登入協助」。身份不相符須由受信任管理人員核對，不要建立另一個身份或把登入資料交給同學。""",
        """**Goal:** find your own duty and requests needing a reply. A reviewed identity binding is required; a school mailbox alone creates neither membership nor Head authority.

1. On **Member sign-in**, choose **Verify email**. Students use @syss.edu.hk and staff use @singyin.edu.hk. If sign-in is unavailable, wait for the school to open access.
2. After verification, activate only your matched account when offered. A supported exchange link returns to that request after sign-in; signing in does not accept it.
3. On **My duties**, read **Next / current duty**: date, time, room and post.
4. Check **My Requests** and open the relevant request to find whose action is needed next.

**Success:** you can identify where and when you are responsible. An empty duty list is not necessarily a login failure.

**Recovery:** use **Sign-in help**. Ask the trusted maintainer to resolve unmatched identity; do not create another identity or share credentials.""")),
    ("questionnaire", "member", ("學年問卷：填寫、修改與查閱", "Annual questionnaire: submit, correct and check"), (
        """1. 從「我的當值」開啟「學年可當值日問卷」，選學年。先核對姓名、班別及該學年隊籍；資料有誤或沒有問卷，請聯絡 Head。學校信箱不會自動授予隊籍。
2. 回答該學年是否首次擔任導學風紀，選可當值日或「暫無可當值日」，簡述未能當值／特殊情況。只有全週均可且無其他情況才填「無」或「N/A」。
3. 按「提交資料」一次，核對儲存及可用日狀態。收集中可修改；儲存後若要再改，先按「核對目前版本（保留輸入）」，比較後「儲存修改」。暫停收集後仍可查看已儲存資料。

**怎樣看結果：**
- **資料已儲存、不另建備份：** 本次提交已儲存；此操作依政策不要求備份，不是備份已核實。
- **已收到、備份已核實：** 舊政策操作已儲存，所需備份已完成。
- **資料已儲存、備份待處理：** 保留收據，交由維護者處理；不要重複提交。
- **此次資料未儲存：** 依提示修正或「核對目前版本（保留輸入）」，比較後再儲存。
- **暫時未能確認：** 留在本頁用「查閱提交結果」核對原提交，不要另送一筆。重新查看最新回覆不能單獨證明原提交的結果。

**可用日：**「已生效」用於常規／Assist. in charge 排班；「待 Head 跟進」保留原可用日，不會直接更改已公布當值。CP 另選日子；若「暫無可當值日」已生效，常規、Assist. in charge 及 CP 均不能排班。

**注意：** 未儲存輸入只保留在目前頁面，不保證離開後可找回。權限失效不表示原提交已取消。""",
        """1. From **My duties**, open **Annual availability questionnaires** and select the academic year. Check your name, class and verified membership for that year. Ask Head about incorrect details or a missing questionnaire; a school mailbox does not grant membership.
2. Answer whether the selected academic year is your first year as a Study Prefect, select available weekdays or **No available weekday**, and briefly explain unavailable days or special circumstances. Use “None” or “N/A” only when available all week with nothing else to add.
3. Choose **Submit details** once and check both the save outcome and availability status. Corrections are allowed while collection is open. After a save, **Check current version (keep input)** and compare before **Save changes**. Saved responses remain readable when collection closes.

**Read the outcome:**
- **Saved, no additional backup required:** this submission is saved under a policy that does not require a backup. This is not a verified backup.
- **Received, backup verified:** a legacy-policy submission is saved and its required backup is complete.
- **Saved, backup repair pending:** keep the receipt and ask the maintainer to resolve the backup; do not submit again.
- **Not saved:** correct the indicated issue or **Check current version (keep input)**, compare, then save.
- **Cannot yet confirm:** stay on this page and **Check submission result** for the original command; do not send another submission. Reading the latest response alone does not establish that command's outcome.

**Availability:** **Applied** sets Regular/Assist. in charge availability. **Head follow-up needed** keeps previous availability; published duties are not changed directly. CP days are selected separately. Applied **No available weekday** prevents Regular, Assist. in charge and CP scheduling.

**Remember:** unsaved input belongs to the current page; recovery after leaving is not guaranteed. Losing access does not mean a submission was cancelled.""")),
    ("roster", "member", ("我的當值與全隊更表", "My duties and the team roster"), (
        """**前提：** 已登入；查看整隊週表須有目前有效的本隊隊籍。

1. 「清單」顯示下一次或進行中的當值。要查其他日子，按「月曆」，再選日期。若學校時區未設定，先向 Head 核對。
2. 要調更，在該次當值下選「申請互調」或所需的代崗方式。同日有多項當值時，先按「申請互調或代崗」。已有申請就按「查看這項調更申請」，更改生效前仍須按原更表當值。
3. 按「查看全隊常規更表」查閱最新生效的週表，核對日期及版本。
4. 本頁在前景時每 30 秒核對一次。返回分頁或重新連線時也會核對。若未能更新，按「重新載入當值」，取得最新安排後才確認。

**記住：** 如要 Head 協助調更，必須在當值週前的星期六中午十二時前提出。其後請私訊可當值的風紀議定互調，再通知 Head。亦可按原有時限在網站申請互調。請以「我的當值」的最新安排為準。""",
        """**Before you start:** sign in. Full-team roster viewing requires current membership in the authorized team.

1. **List** shows your next or current duty. Choose **Calendar** and select a date to check another day. If the school time zone is missing, check with your Head.
2. Under the duty, select **Request a swap** or either cover option. For multiple duties on one day, open **Request a swap or cover** first. For a pending request, select **View this duty change request**. Your original duty stands until the change takes effect.
3. Choose **View the team's weekly roster** and check the dates and version of the latest effective roster.
4. This page checks for updates every 30 seconds while visible, when you return to the tab and after reconnection. If it cannot update, select **Refresh duties** and check the latest arrangement before confirming.

**Remember:** If you need the Head to arrange a change, please ask before 12:00 noon on the Saturday before your duty week. After that, arrange a swap by private message with another available Study Prefect and inform the Head. Online swaps have their own deadline. Check **My duties** for the latest arrangements.""")),
    ("exchange", "member", ("申請互調", "Request a swap from your own duty"), (
        """**前提：** 你有可互調的有效常規當值；對方安排及資格仍有效。此入口不表示 CP／自訂互調已支援。

1. 在自己的當值選「申請互調」。從你想互調的當值開始。
2. 選擇可用的對方安排，填寫原因，然後核對提案。
3. 逐一看「目前安排 → 提議安排」：日期、時段、房間、崗位和雙方姓名。也核對本次編排負擔；服務分鐘不是出席紀錄，公平權重不是分鐘。
4. 如這一更超出可當值範圍，請另行勾選同意。原有日期、時段及崗位限制會保留。如其後獲批新的限制而撞期，請重新申請。
5. 明確確認並提交一次，等候真實收據，再查看申請狀態。

**下一步：** 等待對方在網站回覆；必要時再由 Head 審核。送出申請不等於互調生效。

**若資料改變：** 保留原因，重新核對最新提案及同意；不要重用舊預覽或反覆送出新指令。""",
        """**Before you start:** you own an eligible effective Regular duty; the counterpart duty and eligibility must remain current. This entry does not imply CP/Custom swap support.

1. On the duty you want to swap, choose **Request a swap**.
2. Select an available counterpart assignment, enter the reason and review the proposal.
3. Inspect each **Current → proposed arrangement**: date, times, room, post, seat and both names. Review affected workload; scheduled minutes are not attendance, and fairness weights are not minutes.
4. Give separate consent for a duty outside your availability. Your usual limits stay in place. If a newly approved restriction overlaps the duty, submit a new request.
5. Explicitly confirm and submit once. Wait for a real receipt, then read the request state.

**Next actor:** the counterpart replies on the website; Head review may follow under the existing policy. Submission is not effectiveness.

**If data changes:** retain your reason, review the current proposal and renew consent. Do not reuse stale previews or repeatedly submit new commands.""")),
    ("respond", "member", ("回覆對方的調更申請", "Respond to a swap request"), (
        """**前提：** 你是此申請的對方；其他已登入成員仍無權查看私人申請。

1. 從「我的申請」或對方提供的網站連結開啟申請。若需登入，完成驗證後返回原申請；連結及登入都不會代你同意。
2. 看目前狀態、雙方提議安排、原因及必要的補當值／例外條件。
3. 明確勾選「我已核對這份申請，確認以下決定」。單次例外須另行同意。你亦可拒絕申請。
4. 選「同意互調」或「不同意」（其他類型會顯示相應的確切操作），等候收據。
5. 再看狀態：等待 Head 或等待套用都不是已生效。已套用後，回「我的當值」核對結果。

**失效或逾期：** 不要在 WhatsApp 當作已同意；回最新當值重新核對，需要時提出新申請。""",
        """**Before you start:** you are this request's counterpart. Other signed-in members cannot read the private request.

1. Open **My Requests** or the website link from the applicant. If sign-in is required, return to the protected request afterward. Neither opening the link nor signing in gives consent.
2. Read the state, both proposed duties, reason and required return/exception terms.
3. Check **I reviewed this exact proposal and explicitly confirm the action below**. A one-off exception needs separate consent. You can still decline the request.
4. Choose **Accept exchange** or **Decline** (other request kinds name their exact action), then wait for the receipt.
5. Read the resulting state. Waiting for Head or application is not effective. After application, return to **My duties** and check the result.

**Expired or invalidated:** a WhatsApp reply cannot substitute for website consent. Review current duties and submit a new proposal if appropriate.""")),
    ("status", "member", ("從通知處理調更與查看結果", "Work from notifications and check the result"), (
        """1. **待你回覆：** 查看申請後選擇同意或不同意。若顯示「等待對方回覆」，就等候受邀人回覆。回覆前現行當值照舊。
2. **等待 Head 審核：** Head 下一步處理；雙方同意不等於批准或生效。
3. **已同意，等待套用**　申請人或對方核對後，按「確認更新更表」。如補當值安排仍在草稿內，要等 Head 發布更表後才生效。
4. **調更已生效**　 返回「我的當值」核對現行安排。舊收據和下載檔案可能是歷史版本。
5. **未獲同意／批准、已撤回、已過期、提案失效：** 本申請不能當作已生效。核對現行安排再決定下一步。

**責任：** 調更生效前，請按原有更表當值。重新確認或豁免補當值後，請查看結果，核對更表有沒有改動。

**從通知接續：** 在同一分頁從「我的通知」進入互調、代崗或補當值並取得已確認的收據後，可用「返回原通知檢視」回到原篩選、排序及頁次。若有「處理下一項」，點按後會按當前權限重新尋找後續待辦，可能已無下一項。兩個入口都不會把通知標記已讀或封存。

**失敗與備份：** 結果未明時留在原頁，用原操作的查回或重試入口確認。「已提交，備份待處理」已有收據；交由獲授權維護者處理備份，切勿重送。""",
        """1. **Your reply is needed:** read the request and choose whether to agree. If it says **Waiting for counterpart**, the invited member replies next. Keep your current duty while the reply is pending.
2. **Awaiting Head review:** Head acts next. Bilateral consent is neither approval nor effectiveness.
3. When a change is **Agreed** and awaiting application, the applicant or counterpart can select **Apply to current roster** after checking the details. A return duty on a draft takes effect when the Head publishes the roster.
4. When you see **Duty change effective**, return to **My duties**. Old receipts/downloads may describe historical versions.
5. **Declined, cancelled, expired or invalidated:** do not treat the request as an effective change. Review current duties before a new action.

**Responsibility:** original duties remain until the change takes effect. Return-binding confirmation and obligation waiver do not necessarily change a roster; read their specific outcome.

**Continue from notifications:** if you opened a swap, cover or return-cover task from **My notifications** in the same tab and have a confirmed receipt, use **Back to this inbox view** to return to its filter, sort and page. If **Open next task** is offered, it checks for another task under your current access. There may be none. Neither action marks the notice read or archives it.

**Failure and backup:** if the outcome is unclear, stay on the page and check or retry the original action using the controls provided. If the receipt says **Committed, backup pending**, ask an authorised maintainer to resolve the backup without resubmitting.""")),
    ("reminder", "member", ("用 WhatsApp 提醒對方", "Send a WhatsApp reminder"), (
        """1. 在等候對方回覆的互調、代崗或補當值申請，按「用 WhatsApp 提醒」。
2. 核對收件人和訊息。訊息不會列出姓名、原因或當值詳情。網站設有正式網址時，訊息會附上登入後查看申請的連結。
3. 按「開啟 WhatsApp」。如沒有指定聯絡人，可按「選擇收件人」（視乎裝置支援），或按「複製訊息」貼到對話中。核對對方是誰後才傳送。

對方須在網站回覆。開啟或複製訊息不會送出。離開視窗或斷線後，請重新準備訊息。""",
        """1. On a swap, cover or return duty request awaiting a reply, select **Remind on WhatsApp**.
2. Check the recipient and message. It omits names, reasons and duty details. A configured public website adds a link to the request, which requires sign-in.
3. Select **Open WhatsApp**. If there is no linked contact, use **Choose recipient** on supported devices, or **Copy message** and paste it into the chat. Check who will receive it before sending.

The recipient must reply on the website. Opening or copying a message does not send it. Prepare it again if you leave the window or lose the connection.""")),
    ("return-cover", "member", ("代崗、補當值與恢復原安排", "Cover, return cover and restoration"), (
        """需要別人代崗、之後由你替對方當值，請選「申請代崗（須補當值）」。如只請對方代崗，請選「申請代崗（毋須補當值）」。

1. **申請代崗**　選「代崗成員（必選）」，填寫原因和你可補當值的日期、時段及崗位，再按「核對代崗與補當值條件」。核對後，勾選「我同意這次代崗及以上補當值條件」，再確認邀請。
2. **等待生效**　雙方同意後，按頁面顯示的狀態跟進審核。代崗生效前，原有當值維持不變。
3. **選一更補當值**　代崗生效後，到「補當值安排與進度」。曾替人代崗的一方可按「選一更讓對方接替」，從自己已發布的當值選一更。須補當值的一方收到提案後，核對日期、崗位和時段，按需要回覆。
4. **如果選的是草稿**　先核對雙方同意的安排。顯示「待更表發布」時，由 Head 核對並發布。發布後到「我的當值」查看實際安排。
5. **核對進度**　已安排的補當值在時段結束後，系統才按更表和 Head 的例外紀錄更新完成狀態。實際出席須另行核對。

如要恢復原安排或豁免補當值，請從同一項紀錄提出並重新確認。「撤回邀請」只適用於尚可撤回的邀請。""",
        """**Before you start:** choose **Request cover with a return duty** to arrange a separate return duty after the initial cover takes effect.

1. Select **Covering member (required)**, enter a reason and the dates, times and posts you can take in return, then choose **Review cover and return terms**. The preview is not submitted. Review it personally before checking **I explicitly consent to the cover and return terms above**, then use the offered confirmation.
2. Both parties review/consent, then follow the current review/application policy. The linked obligation starts only when first cover actually takes effect.
3. Open the linked return under **Return duty arrangements and progress**. Choose an upcoming published duty, or look for a duty in a draft roster. Check the date, post and both names in the preview and see whether the other prefect needs to agree again.
4. When return cover awaits publication, the operator acts next; members cannot publish. After publication, check the effective return and the same obligation. Effective is not settled. Automatic deemed fulfilment after service ends is not attendance verification; recorded Head exceptions remain.
5. Restoring assignments or waiving an obligation requires its distinct review/consent path. Withdrawing an invitation does not cancel a published duty.

**Changed arrangements:** inspect the same obligation and its history, then review current posts. Do not create duplicate debt or assume an old promise can still be applied directly.""")),
    ("availability", "member", ("恆常可當值日與指定日期變更", "Recurring availability and date-specific changes"), (
        """1. 在「我的可當值日」核對恆常安排。只改一日或幾日，展開「指定日期請假／新增可當值日」。
2. 選「請假」或「新增可當值日」，再選常規週表或 CP。只改一日填「日期」即可。多日才填結束日期及勾選適用星期。
3. 如要請假，選整日、指定時段、指定崗位或兩者，填寫原因。選「查看日期及變更預覽」，核對受影響的當值，再提交。
4. 新增可當值日儲存後即時生效。請假須等候 Head 批准。已發布的當值由 Head 保留或另行安排，請核對最新更表。
5. **恢復個別時段或崗位**　到「申請及調整紀錄」找出原申請，按「解除這項限制」。改回整日可當值會保留個別限制。其他重疊限制仍然適用。""",
        """1. Check your recurring days in **My availability**. For specific dates, open **Request time off / add available dates**.
2. Select **Request time off** or **Add available dates**, then Regular roster or CP. For one day, enter just the date. For several, add the end date and tick the relevant weekdays.
3. For time off, choose a whole day, a time, a duty or both. Give a reason, select **Review dates and changes**, check the duties affected and submit.
4. Added dates take effect when saved. Time off needs Head approval. Check the latest roster because the Head can keep or reassign published duties.
5. To restore a time or duty, open **Requests and adjustments** and select **Lift this restriction** on the original request. A whole-day change keeps individual restrictions in place. Other overlapping restrictions still apply.""")),
    ("recovery", "member", ("斷線、舊畫面與重試", "Connection loss, stale screens and retry"), (
        """1. **正在輸入時資料更新：** 保留原因和選擇，但重新核對提案；舊預覽和同意會失效，不能直接提交。
2. **連線中斷：** 請留在原頁。短暫斷線後，按「重新核對」並核對雙方當值，再親自勾選同意。網站不會自動重送。
3. **操作未確認：** 留在原頁，不要另建同樣申請。使用該頁提供的「查閱提交結果」或「重試原操作」；並非每頁都有兩者。最新列表或重新登入不能單獨證明原指令結果。離開或重新載入後，不保證仍保留原操作及未儲存輸入。
4. **已逾期／安排被改動：** 回「我的當值」核對目前版本，再建立合適的新提案。
5. **登入失效：** 受保護內容會移除。重新驗證，若仍無法使用，找受信任管理人員處理。

**怎樣看收據：**「不另建備份」表示此操作依政策不要求備份，不是「備份已核實」；舊政策的「備份待處理」仍表示已儲存，不應重送。

**安全原則：** 儲存、批准、生效、備份完成是不同結果；以實際收據為準。不要用 WhatsApp 回覆替代網站上的必要同意。""",
        """1. **Data changes while typing:** retain your reason/selections, but review the proposal again. Stale previews and consent are invalidated.
2. **Offline:** keep the form open. After a brief interruption, choose **Refresh**, check both duties and give consent again. The site will not resubmit for you.
3. **Action unconfirmed:** stay on the original page; do not create a duplicate. Use its **Check submission result** or **Retry original action** when offered; not every page has both. The latest list or signing in again alone cannot establish the original command’s outcome. Leaving or reloading may lose the retained command and unsaved input.
4. **Expired or changed assignment:** return to **My duties**, check the current version and create an appropriate new proposal.
5. **Authorization lost:** protected content is removed. Verify again; ask the trusted maintainer if access remains unavailable.

**Read the receipt:** **No additional backup required** means the policy does not require a backup, not **Backup verified**. Legacy **Backup pending** still means saved; do not resubmit.

**Safety:** saved, approved, effective and backup-complete are different outcomes. Read the actual receipt. WhatsApp replies never replace required website consent.""")),
    ("security", "member", ("帳戶與登入安全", "Account and sign-in safety"), (
        """1. 從頁首開啟「個人設定」，只核對自己的登入身份；管理他人的帳戶及權限須另有 System Administrator 授權。
2. 停用一個登入方式不會釋放它的信箱綁定；暫停整個帳戶會阻擋所有登入，但不會取消隊籍或當值。
3. 更換信箱、轉移綁定或修正身份須由獲授權管理者核對，再按流程完成真正的身份驗證；不要自動合併同名者。
4. 共用裝置使用完畢後明確登出。登出會撤銷這次會話，包括已開啟的操作頁面。

**協助：** 回「登入協助」。不要公開真實信箱、驗證碼、私人的申請原因或系統密鑰。此操作手冊不代表真實 OTP 已啟用。""",
        """1. Open **Personal settings** from the page header and review only your own sign-in identity. Managing other accounts and access requires a separate System Administrator grant.
2. Disabling one login does not release its email binding. Account-wide suspension blocks every login but does not cancel membership or duties.
3. Email transfer or identity correction requires authorized review and genuine verification. Identical names must not be automatically merged.
4. Explicitly sign out after using a shared device. Sign-out revokes this session, including already-open work pages.

**Recovery:** use **Sign-in help**. Never publish real addresses, verification codes, private request reasons or secrets. This guide does not mean live OTP is enabled.""")),
    ("head-calendar", "head", ("Head：規則生效日期", "Head: rule effective dates"), (
        "已有草稿保留原設定。要改用新安排，展開「規則與重新生成」，按「核對並採用目前規則」，核對差異後按「確認重新生成」。儲存生效日期不會改變已發布更表。",
        "Existing drafts retain their saved settings. Open Rules and regeneration, choose Review and adopt current rules, check the differences, then Regenerate. Saving effective dates does not change published rosters.")),
    ("head-rosters", "head", ("Head：排表、發布與調更", "Head: prepare, publish and adjust rosters"), (
        """**前提：** 目前有效的本隊 Head 權限。從 [完整排表工作區](/members/head/rosters)開始；草稿與已發布安排是兩個不同階段。

### 已有草稿：直接繼續核對

在完整排表工作區選正確模式，再到「草稿與歷史」選該份表的「查看」。先核對實際日期、模式及草稿版本，不需要重新生成。同為 v1 的不同週表仍是不同安排，不能只靠版本號辨認。舊核對頁仍可選「開啟完整排表工作區」，繼續同一份已儲存草稿。

### 新建一週草稿

1. 選「常規週表」及「建立草稿」，填寫「週一日期」。需要時展開「停開日與生成選項」，勾選本週要停開的日期；沒有額外停開日就不選。更改週次後須重新核對原有每日選擇。
2. 核對本次週日期、停開日期、規則版本及每日選擇摘要。要修改規則，可選「崗位與排班規則」；儲存規則不會自動重排、採用或發布既有草稿。
3. 選「生成草稿」，完成後選「核對草稿」。這只建立待核對版本，成員不會把它當作已發布當值。CP／自訂模式會先要求核對日期、房間、人手與時段，再明確生成。

### 常規週表：從指定日期改用另一套規則

- 先在「崗位與排班規則」儲存要使用的規則版本，再開啟「規則生效日期」。尚未儲存的編輯不會成為可選版本。
- 「其餘日期使用的規則」是沒有指定期間時採用的基準。按「新增期間」，填寫包括首尾兩日在內的開始及結束日期，再選「使用規則」。期間須在同一學年內，互不重疊；沒有期間時，所有日期使用基準規則。
- 例如星期三至五改用新房間，就為這三日指定新版本，星期一、二仍用基準。按「儲存生效日期」，返回排更後核對各日期的規則摘要，再按「生成草稿」。
- 已有草稿會保留原設定。要改用新安排，在草稿展開「規則與重新生成」，選「核對並採用目前規則」，核對受影響日期及差異後按「確認重新生成」。單純重新生成會保留草稿原有規則；已發布更表不會因儲存生效日期而改變。

### 核對後明確發布

4. 在「按日操作」或「整週概覽」核對人選、日期、房間、時段、空缺及停開。選「儲存修改」繼續編輯，或選「儲存並核對發布」。後者在確認本次儲存版本、沒有新修改且備份無阻後開啟發布確認框。已儲存的草稿可預覽、下載，或稍後選「核對並發布」。
5. 在確認框核對日期、模式及草稿版號。若有空缺，先回原班格處理。有適用的待審補當值時，可逐筆按「核對補當值安排」。批准、拒絕或申請失效取得原收據，且備份狀態允許後，同一框會更新餘下待辦和發布條件。等候對方同意時，按畫面所示處理。若無法更新，保留輸入及收據，再按「重新核對此草稿的發布」。
6. 有停開的當值安排時，須填寫「批准來源」；「停開原因」可選填。已有同意的補當值可一併發布時，核對替換並另行勾選。若核對依據已變，須重新確認適用項目。最後親自勾選「我已核對安排及上述例外」，按「確認發布」一次。收到正式版號後，選「查看已發布更表／下載」核對日期和版本。

### 已發布後的同表互調

先與相關成員議定安排，再在「已發布更表」選正確週次。可按來源旁的互調按鈕，再點選要互調的當值。「整週概覽」亦可拖曳來源旁的把手。伺服器核對後才有互調預覽。亦可從「登記已議定調更」選「同表互調」及另一項當值。

核對雙方的「目前當值」與「互調後」安排，按「確認互調」發布新版本。「返回調整」會保留所選當值；「撤回修改」會清除本次選擇並返回更表。須先與雙方議定才確認。遇到鎖定、衝突或版本過期，請重新核對最新安排。

**按收據接續：**「草稿已儲存」可繼續編輯或核對發布。「已發布」可查看正式更表及版號。「已提交、備份待修復」請保留操作收據，循原入口核對備份，或交由獲授權維護者修復，勿重送。若只儲存了審核路由，修復後仍須回原草稿重新核對並親自發布。

### 儲存或發布時斷線

留在原頁等候重新連線。看到「重新核對權限」時，按一下便可核對登入狀態。儲存時選「核對儲存結果」，首次發布時選「核對原操作結果」。若仍未查到收據，可再核對，或用原頁的重試按鈕繼續同一次操作。看到收據後按版號核對，毋須重送。

若頁面已重載或要求重新登入，先到「草稿與歷史」及「已發布更表」查看最新版本，再決定是否需要繼續。""",
        """**Before you start:** current Head authority for this team. Open the [full roster workspace](/members/head/rosters). A draft and a published roster are different stages.

### Continue an existing draft

Choose the correct mode in the full workspace, then **Drafts and history → View** for the saved roster. Check its actual dates, mode and draft version; do not generate it again. Two weeks can both be v1, so version alone does not identify the roster. The older review page can also **Open full roster workspace** for that same saved draft.

### Create a new weekly draft

1. Select **Regular roster → Create a draft**, then its **Monday**. Expand **Closures and generation options** when needed and select this week's closed dates. Leave all unselected if there are no additional closures. Recheck any retained daily choices after changing the week.
2. Check the displayed week, closed dates, rules revision and daily choices. Use **Posts and scheduling rules** when rules need editing. Saving rules does not automatically adopt them, regenerate or publish an existing draft.
3. Choose **Generate draft**, then **Review draft** when it finishes. This creates a reviewable version, not a published roster. CP/custom modes first require review of dates, rooms, staffing and hours before explicit generation.

### Regular rosters: use different rules from a chosen date

- Save the required version in **Posts and scheduling rules**, then open **Rule effective dates**. Unsaved rule edits are not available for selection.
- **Rules outside these periods** is the baseline. Choose **Add period**, enter its inclusive start and end dates, and select **Use rules**. Periods must stay within the school year and must not overlap. With no periods, every date uses the baseline.
- For example, assign a new room's rule version to Wednesday–Friday while Monday and Tuesday keep the baseline. Choose **Save effective dates**, return to the roster and review the rules shown for each date before choosing **Generate draft**.
- Existing drafts retain their saved settings. To use the new arrangement, open **Rules and regeneration → Review and adopt current rules**, check the affected dates and differences, then choose **Regenerate**. Ordinary regeneration preserves the draft's original rules. Saving effective dates does not change published rosters.

### Review and explicitly publish

4. Use **Daily view** or **Period overview** to review assignees, dates, rooms, hours, vacancies and closures. Choose **Save changes** to keep editing, or **Save and review publication** to open confirmation once the exact saved version is verified, there are no new edits and backup is clear. You can preview or download a saved draft, or choose **Review and publish** later.
5. In the confirmation dialog, verify the dates, mode and draft version. Resolve vacancies in the original seats. For a pending return-cover review, choose **Review return cover here** and handle each request individually. Once an approval, rejection or invalidation has a confirmed receipt and backup permits it, the same dialog refreshes remaining requests and publishing requirements. Follow the on-screen instructions if the counterpart still needs to consent. If refresh fails, keep the receipt and inputs and choose **Review publication for this draft again**.
6. For closed seats, enter the **Approval source**. The **Closure reason** is optional. Review and separately confirm any agreed return-cover replacements that can be included. Confirm the applicable items again if what you reviewed has changed. Personally tick **I have reviewed the assignments and exceptions**, then select **Publish** once. Once the receipt shows a published version, use **View published roster / download** to verify dates and version.

### Swap duties after publication

Agree the arrangement with the affected members first, then select the correct published week. Choose a swap source, then select a marked seat. In **Period overview** you can also drag the handle beside the source. The server checks the pair before showing a preview. You can also choose **Swap within this roster** and select the second duty under **Record an agreed change**.

Check the **Current** and **After swap** assignees for both duties, then choose **Confirm swap** to publish a new version. **Back to edit** keeps the selected duties. **Discard changes** clears the selection and returns to the roster. Confirm only once both members have agreed. If a duty is locked, there is a conflict, or the version has changed, review the latest roster.

**Follow the receipt:** a saved draft can still be edited or reviewed for publication. A published roster can be opened and checked against its official version. If the action committed and backup repair is pending, keep the receipt and command. Check its backup through the original action or ask an authorised maintainer to repair it. If only the review routing was saved, return to the same draft after repair, review it again and publish yourself.

### If the connection drops during save or publication

Stay on the page while it reconnects. If prompted, select **Check access again**. Choose **Check save result** for a draft or **Check original outcome** for the first publication. If there is no receipt yet, check again or use the retry button on the same page. Once you see a receipt, check the version without submitting again.

If the page reloads or you need to sign in again, check the latest versions in **Drafts and history** and **Published rosters** before continuing.""")),
    ("head-questionnaire", "head", ("Head：管理學年問卷", "Head: manage annual questionnaires"), (
        """**前提：** 有效的本隊 Head 權限；先核對所選學年的名冊及登入綁定。

1. 開啟[學年問卷管理](/members/head/availability-collections)，在「學年起始年份」填 2026，建立 2026/27 問卷。「建立問卷（先暫停收集）」不會立即開放。
2. 進入問卷，核對學年，再按「開放收集」並確認。使用頁面的「成員填寫連結」。
3. 查看「應填／已收到／待核對／名冊外歷史」，用姓名或班別「搜尋／核對」，再「查看回覆」。分清尚未提交、暫無可當值日已生效、可用日待處理及常規／Assist. in charge 可用日已生效；收到回覆不等於已套用。
4. 對待處理回覆按「重新核對待處理可用日」，比較目前及要求日子。須先按既有流程處理列出的安排；只有核對通過才可「確認套用這份回覆」。這不會取消安排、代替批准或直接修改已公布當值。
5. 收集完成後按「暫停收集」並確認；停止新提交及修改，保留所有回覆。已儲存回覆仍可重新核對待處理可用日。

**未能確認建立或開關結果：** 先重新核對列表或狀態；問卷已存在或已達到所需狀態，就不要再建立或切換。只可在原頁仍保留原操作時重試同一未改動的意圖；重新載入或離開頁面不會保留原操作。已儲存但備份待處理時保留畫面的結果訊息，交由維護者處理，不要重做已確認的操作；此管理頁沒有成員表單的「查閱提交結果」功能。

**套用結果：** 已提交時分清備份已核實或待處理，不要重做。明確未提交時重新核對；結果未知時，本頁可「重試原套用指令」，可能回傳原收據或完成尚未提交的工作，不會自動重試。不要另建指令；離開或重新載入後不保證保留原指令。

**權限：** 問卷答案不能代替隊籍核對、授權、現有安排的處理或排班流程。""",
        """**Before you start:** active Head authority for this team; verify the selected year's roster and login bindings.

1. Open [annual collection management](/members/head/availability-collections). Enter 2026 under **Academic year starting in** for 2026/27, then **Create closed collection**. Creation does not open submissions.
2. Open the collection, check the year, then **Open collection** and confirm. Use its **Member form link**.
3. Review expected, received, clarification and historical counts. **Search / refresh** by name or class, then **View response**. Distinguish awaiting response, no availability applied, availability pending and Regular/Assist. in charge availability applied. A received response is not necessarily applied.
4. **Review pending availability**, comparing current and requested days. Resolve the listed arrangements through existing workflows first. Only a successful review enables **Apply this reviewed response**. This does not cancel assignments, replace approval or directly change published duties.
5. When finished, **Close collection** and confirm. New submissions and corrections stop; existing responses remain. Pending availability can still be reviewed for a saved response.

**Unconfirmed creation or state change:** refresh the list or state first. If the collection exists or already has the intended state, do not create or toggle again. Retry only the unchanged original action while its command remains on the same page; reload or navigation does not retain that command. If saved with backup repair pending, retain the displayed result and ask the maintainer to resolve it; do not repeat a confirmed operation. This management page has no Member-form **Check submission result** control.

**Application outcome:** distinguish committed with verified backup from committed with backup repair pending; do not repeat either. After confirmed non-commit, review again. For an unknown outcome, this page offers **Retry original application**, which may return its receipt or complete work not yet committed; it never retries automatically. Do not create another command. Reload or navigation does not guarantee retention of the original command.

**Authority:** questionnaire answers do not replace verified membership, authorization, existing-arrangement resolution or scheduling workflows.""")),
    ("head", "head", ("Head：審核與發布交接", "Head: review and publication handoff"), (
        """**前提：** 目前有效的本隊 Head 權限；一般技術 Admin 或學校信箱不會授予它。

1. 在 Head 申請列表查看待處理項目，核對精確安排、雙方必要同意、原因及目前阻塞者。
2. 緊急時段重新路由的申請按已設定政策處理。Head 可在自己參與的本隊申請直接使用真實 Head 權限，但不能偽造對方同意。
3. 可按需要填寫決定原因。勾選「我已核對這份申請，確認以下決定」，再選頁面提供的批准／拒絕操作。核對處理結果。草稿內的補當值安排要到該份更表發布後才生效。
4. 在「可當值日管理」核對請假日期、時段及崗位。若要更改已發布的安排，選「逐項協調安排後批准」，逐項決定保留、替補或留空。按「核對整組協調」，再按「確認批准並更新更表」。
5. 離隊處理須分清「先結束隊籍、之後處理影響」與「結束隊籍並一併調整」；本隊的行政豁免須確認影響，並保留通知及歷史紀錄。原因可選填。Head 自己離隊交由 System Administrator 處理。

隊伍管理操作的原因可選填。如果你以當事人身分提出自己的申請，仍須按該表單的要求填寫。

**範圍：** 請 Head 協助調更的限期是當值週前的星期六中午十二時，必須在此之前提出。之後仍可登記已議定的調更。不要用電話對應或信箱綁定授予權限；真實設定及復原演練另需授權。""",
        """**Before you start:** current Head authority for this team. Technical Admin access or a school mailbox does not grant it.

1. Open pending Head requests; inspect exact arrangements, required bilateral consent, reasons and current blockers.
2. Handle emergency re-routing under configured policy. A participating Head may use their truthful own-team authority, never fabricate counterpart consent.
3. Add a decision reason if helpful. Check **I reviewed this exact proposal and explicitly confirm the action below**, then use the offered approval/decline action. Check the version receipt. Approved draft returns remain pending until the operator reviews and publishes that roster.
4. Check the dates, times and duties under **Availability management**. To update published duties, select **Resolve affected duties and approve** and choose whether to retain, replace or leave each duty vacant. Review the changes, then select **Approve and update roster**.
5. Distinguish ending membership now with later impact handling from atomic termination with adjustments. For an own-team departure waiver, confirm the impact and retain notices and history. The reason is optional. A departing Head needs System Administrator handling.

Reasons are optional for team management actions. If you submit your own request as a participant, follow that form’s requirements.

**Boundary:** Requests for the Head to arrange changes must reach the Head before 12:00 noon on the Saturday before the duty week. The Head can still record an agreed change afterwards. Contacts and mailbox bindings do not grant authority. Real configuration and supervised recovery require separate authorization.""")),
    ("system-admin", "system-admin", ("系統管理員：例外及復原", "System Administrator: exceptions and recovery"), (
        """**前提：** 另行授予的有效全域權限；不是技術 ADMIN、登入成功或一般 Head。

1. 開啟「補當值豁免審核」，在「選擇補當值安排」按原代崗日期及雙方姓名找出紀錄。按「核對影響」查看原崗位及受影響的申請。
2. 核對身分、隊籍、現行當值、補當值安排及通知；同名、雙帳戶及合併後歸屬不明時須明確處置，不自動合併憑證或權限。
3. 全域例外原因可留空，但影響確認、交易時重核、結構完整性及真實行為者證據不可省略。
4. 勾選「我確認以全局管理權限豁免，不代表對方同意」，按「確認行政豁免」一次，核對收據與通知。若顯示備份待修復，操作已提交；保留指令 ID 及版本收據，交由獲授權維護者處理，不另建重複指令。圖中保留的影響預覽是提交前資料，不是尚未提交的證明；教學未執行復原，也沒有虛構的復原按鈕。通知接受不等於送達或同意；對外電郵須先完成獲授權的設定及啟用。
5. 復原舊業務資料不能復活較新的停權／登入撤銷／綁定／授權決定。有未能核對的安全證據時交由受控復原審查，不直接恢復存取。

**未授權事項：** 不在本機教學中配置真實聯絡人、啟用 OTP、授予真實全域權限或部署。維護者專用的首次信箱設定不是一般 Head／Member 權限。""",
        """**Before you start:** a separate active global grant—not technical ADMIN, ordinary Head status or successful sign-in.

1. On global obligation administration, select the exact target in **Choose a return duty**, then **Review impact** to create a version-bound preview.
2. Review identities, memberships, duties, obligations and notifications. Explicitly resolve duplicate names, two-account conflicts and ambiguous post-merge attribution; never automatically combine credentials or privileges.
3. Global-override reasons are optional. Impact confirmation, transaction-time checks, structural integrity and truthful actor evidence remain mandatory.
4. Check **I am waiving this return duty as an administrator. This does not record consent from the other member.**, then choose **Confirm administrative waiver** once. Inspect the receipt and notices. **Backup repair pending** means committed: retain the command ID/version receipt and ask the authorized maintainer to repair the backup; do not create a duplicate command. The retained impact panel is pre-commit history, not proof of an unsubmitted operation. No recovery was performed in this tutorial and no restore button is implied. Transport acceptance is not delivery or consent; external email requires authorized configuration and activation before sending.
5. Restoring older business data must not resurrect newer suspension, revocation, binding or grant decisions. Unreconciled security evidence requires controlled recovery review.

**Outside local tutorials:** no real contact configuration, live OTP, real global grants or deployment. Maintainer-only initial mailbox setup is not an ordinary Head/Member capability.""")),
)
