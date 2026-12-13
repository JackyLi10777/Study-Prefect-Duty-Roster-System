"""Stage-specific, read-only pointers into the real Head roster workflows."""
import re


def head_tour_groups(context, path, query, word):
    if not context.get('teamHead') and not (context.get('systemAdministrator') and context.get('studyWorkYear') is not None):
        return []

    def step(target, zh_title, en_title, zh_text, en_text, **options):
        return dict(selector=f'[data-testid="{target}"]', title=word(zh_title, en_title),
                    text=word(zh_text, en_text), **options)

    def group(when, steps, **options):
        return dict(when=when, steps=steps, **options)

    if path == '/members/head' and query.get('task') == 'published':
        return [group('[data-testid="head-registration-week"]', [
            step('head-registration-week', '選擇已發布更表', 'Choose a published roster',
                 '按週次選擇要查看的更表；這裏不會生成或發布新草稿。',
                 'Select the published week to inspect. This does not create or publish a draft.'),
            step('head-registration-load', '載入目前版本', 'Load the current version',
                 '選好當值週便會顯示更表。要核對最新安排，可按「重新載入」。',
                 'The chosen week opens automatically. Choose Reload to check for updates.', continueHere=True),
            step('head-registration-current', '核對目前版號', 'Check the current version',
                 '日期及發布版號識別目前安排；歷史通知或下載檔案可能屬較舊版本。',
                 'Dates and the publication version identify the current duties. Historical notices and downloads may refer to an older version.'),
            step('head-registration-export', '下載或明確登記調更', 'Download or record a change',
                 '可下載目前已發布更表；議定調更必須另外核對並明確登記，閱表不會改動安排。',
                 'Download the current publication. Agreed changes need their own explicit review and record; reading never alters duties.'),
        ])]
    if not (path == '/members/head/rosters' or path.startswith('/members/head/rosters/')):
        return []

    # The host is the existing confirmation modal, not a new consent surface.
    modal = '[data-testid="dated-publish-confirm"]'
    source_step = step('roster-publication-source', '核對發布來源', 'Check the publication source',
             '核對這次的日期、模式及已儲存草稿版號。',
             'Check the dates, mode and saved draft version.')
    reviewed_step = step('dated-publish-reviewed', '確認整份更表', 'Confirm the whole roster',
             '核對安排及停開資料後，親自勾選這一項。',
             'Tick this after checking the assignments and any approved closures.', continueHere=True)
    publish_step = step('dated-confirm-publish', '確認發布', 'Publish the roster',
             '資料齊備並勾選後，由你按「確認發布」。取消會返回草稿。',
             'Once the details and confirmations are complete, choose Publish. Cancel returns to the draft.',
             continueHere=True, allowDisabled=True)
    cancel_step = step('dated-cancel-publish', '返回原草稿', 'Return to the draft',
             '按「取消」保留草稿。處理畫面列出的事項後，從同一份草稿重新核對。',
             'Choose Cancel to keep the draft. Review the same draft again after the outstanding items are resolved.', continueHere=True)
    blocked_return = step('dated-return-blocker', '仍需核對的補當值條件', 'Outstanding return-cover requirement',
             '按畫面所列原因處理。仍欠對方同意時，等對方親自回覆。',
             'Follow the reason shown here. If consent is still needed, wait for the counterpart to respond.')
    groups = [
        group('[data-testid="dated-routing-backup-pending"]', [
            step('dated-routing-backup-pending', '補當值審核已儲存，備份待修復', 'Return-cover review updated; backup pending',
                 '更表尚未發布。請保留草稿，毋須重複儲存這次更新。',
                 'Publication is on hold. Keep the draft and avoid repeating this update.'),
            step('dated-routing-command', '查看操作參考編號', 'Find the operation reference',
                 '展開「追溯資料」，把操作參考編號交給獲授權的維護操作者。',
                 'Open Reference details and give the command reference to the authorized maintenance operator.'),
            step('dated-routing-repair-owner', '由維護操作者修復', 'Who repairs the backup',
                 '修復後回到原草稿重新核對。仍欠的批准須由有權人士另行處理。',
                 'Return to this draft after repair. Any outstanding approval still needs its authorized reviewer.'),
            blocked_return, cancel_step], host='dated-publish-confirm'),
        group('[data-testid="dated-return-blocker"]', [source_step, blocked_return,
            step('dated-inline-return', '核對補當值安排', 'Review return cover here',
                 '逐筆核對及決定。收據已確認且備份狀態允許後，本框會更新餘下待辦和發布條件。',
                 'Review and decide one request at a time. The dialog refreshes remaining tasks and publishing requirements after a confirmed receipt when backup permits.',
                 continueHere=True),
            cancel_step], host='dated-publish-confirm'),
        group('[data-testid="dated-return-consent"]', [
            source_step,
            step('dated-return-change', '核對補當值前後的安排', 'Compare the return-cover assignment',
                 '核對日期、時段、崗位及接替當值的風紀。',
                 'Check the date, hours, post and prefect taking over.'),
            step('dated-return-consent', '確認納入本次發布', 'Include the agreed replacements',
                 '核對已獲同意的替換後，親自勾選。另須核對整份更表。',
                 'Tick this to include the agreed replacements. You must also confirm the whole roster.', continueHere=True),
            reviewed_step, publish_step], host='dated-publish-confirm'),
        group('[data-testid="dated-approval-reason"]', [source_step,
            step('dated-approval-reason', '核對停開原因', 'Review the closure reason',
                 '核對停開安排，並按欄位提示填寫原因和批准來源。',
                 'Review the closures and follow the instructions for the reason and approval source.', continueHere=True),
            step('dated-approval-source', '註明批准來源', 'Record the approval source',
                 '填寫可核對的批准來源，再確認整份更表。',
                 'Enter the source of the approval before confirming the roster.', continueHere=True),
            reviewed_step, publish_step], host='dated-publish-confirm'),
        group(modal, [source_step,
            step('dated-publish-unavailable-count', '核對停開安排', 'Review closures',
                 '查看有多少項當值停開。', 'Check how many duties are closed.'),
            reviewed_step, publish_step], host='dated-publish-confirm'),
    ]
    if re.fullmatch(r'/members/head/rosters/(?:DRAFT|ROSTER)-[0-9a-f]{32}', path):
        groups += [
            group('[data-testid="dated-open-publication"]', [
                step('dated-receipt', '核對實際收據', 'Read the actual receipt',
                     '核對發布版號及備份狀態，再開啟已發布更表。',
                     'Check the publication version and backup status, then open the published roster.'),
                step('roster-source-version', '原草稿已鎖定', 'The source draft is now locked',
                     '來源草稿現已鎖定；後續安排請查看已發布版本。',
                     'The source draft is now locked. Use the published version to check current duties.'),
                step('dated-open-publication', '查看已發布安排', 'Open the published duties',
                     '開啟已發布更表核對日期及版號，或下載該版本。',
                     'Open the publication to verify its dates and version, or download that revision.', continueHere=True),
            ]),
            group('[data-testid="dated-review-version"]', [
                step('dated-receipt', '版本需要核對', 'The version needs review',
                     '伺服器版本已變；保留本頁修改，先比較再儲存。',
                     'The server version changed. Retain your edits and compare before saving.'),
                step('dated-pending', '本頁修改仍保留', 'Local edits remain',
                     '待儲存的變更仍在本頁，不能把過時版號當成已儲存。',
                     'Pending edits remain on this page. An old version is not a successful save.'),
                step('dated-review-version', '按原流程比較', 'Review through the original workflow',
                     '核對伺服器版本並比較本頁修改，再決定如何儲存。',
                     'Review the server version and compare your edits before deciding how to save.', continueHere=True),
            ]),
            group('[data-testid="dated-vacancy-summary"]', [
                step('dated-vacancy-summary', '空缺阻止了發布', 'Vacancies blocked publication',
                     '更表有空缺，尚未發布。',
                     'The last publication review was refused because required seats were vacant. Nothing was published.'),
                step('dated-locate-vacancy', '前往空缺班格', 'Locate a vacant seat',
                     '按日期和崗位選擇空缺，再安排人選或記錄停開。',
                     'Choose a vacancy by date, post and seat to open the draft editor.', continueHere=True),
                step('dated-publish', '重新核對才可繼續', 'Review again before continuing',
                     '補上人選或核准停開後先儲存，再重新核對發布。',
                     'Save the filled seats or approved unavailability, then review publication again.', continueHere=True, allowDisabled=True),
            ]),
            group('[data-testid="dated-pending"][data-unsaved="true"]', [
                step('roster-source-version', '正在編輯的版本', 'Version being edited',
                     '本頁以這個已儲存版本為基礎；選人或留空只會先成為本頁修改。',
                     'Edits are based on this saved version. Selecting a person or vacancy first stages a local change.'),
                step('dated-pending', '尚未儲存', 'Not saved yet',
                     '這裏顯示待儲存項目；關閉教學、返回或重新整理都不是儲存。',
                     'This count shows pending edits. Closing the tour, going back or reloading does not save them.'),
                step('dated-save', '明確儲存修改', 'Save explicitly',
                     '按「儲存修改」取得草稿收據，之後可繼續編輯。',
                     'Choose Save changes to get a draft receipt and continue editing.', continueHere=True),
                step('dated-save-review', '儲存並核對發布', 'Save and review publication',
                     '此按鈕儲存草稿。版本和備份可以核實後才開啟確認框，最後由你親自發布。',
                     'This saves the draft. The confirmation dialog opens once version and backup checks pass. You publish it yourself.', continueHere=True),
                step('roster-back-to-list', '離開前先決定', 'Decide before leaving',
                     '原有未儲存提示仍會生效；請先決定儲存，或明確放棄本頁修改。',
                     'The original unsaved-change guard remains. Save first, or explicitly discard local edits.'),
            ]),
            group('[data-testid="dated-publish"]', [
                step('roster-source-version', '核對草稿版號', 'Check the draft version',
                     '先核對日期、模式及版號，再檢查每一項當值安排。',
                     'Check the dates, mode and version before inspecting each assignment.'),
                step('workspace-week-view', '比較整份安排', 'Compare the full roster',
                     '可選每日或整週檢視；點選班格後按原流程選人或處理空缺。',
                     'Switch between day and week views. Choose a seat to select a person or handle a vacancy through the normal editor.'),
                step('dated-pending', '核對已儲存狀態', 'Check the saved state',
                     '待儲存數目為零時，可以核對已儲存版本。',
                     'When the pending count is zero, you can review the saved version.'),
                step('dated-publish', '核對並發布', 'Review and publish',
                     '開啟確認框，再核對日期、版本及例外，並親自勾選確認。',
                     'Open the confirmation dialog, review the dates, version and exceptions, then check the confirmation yourself.', continueHere=True),
            ]),
            group('[data-testid="dated-download"]', [
                step('roster-source-version', '目前已發布版號', 'Current published version',
                     '核對這份已發布更表的日期及版號；下載是該版本的快照。',
                     'Check the publication dates and version. A download is a snapshot of that revision.'),
                step('workspace-week-view', '查看安排', 'Inspect duties',
                     '切換每日或整週檢視，核對房間、時間及人選。',
                     'Use day or week view to check rooms, times and assignees.'),
                step('dated-download', '下載已發布更表', 'Download the publication',
                     '下載這個已發布版本；議定變更請使用「登記已議定安排」。',
                     'Download this published revision. Use Record an agreed change for agreed updates.', continueHere=True),
            ]),
        ]
        return groups

    mode = query.get('mode', 'weekly')
    if path.endswith('/history'):
        groups.append(group('[data-testid="roster-summary-identity"]', [
            step('roster-mode-navigation', '保留排表模式', 'Keep the roster mode',
                 '先確認常規、CP 或自訂模式；各模式的歷史記錄分開顯示。',
                 'Confirm Regular, CP or Custom. Each mode has its own history.'),
            step('roster-summary-identity', '按日期和狀態選表', 'Choose by dates and status',
                 '同時核對日期、草稿版號與發布版號；不能只憑 v1 分辨。',
                 'Check the dates, draft version and publication version together. A v1 label alone does not identify a roster.'),
            step('roster-open-summary', '開啟原記錄', 'Open the original record',
                 '關閉導覽後開啟；返回時會保留這個模式及歷史頁次。',
                 'Close the tour to open the record. Returning preserves the mode and history page.', continueHere=True),
        ]))
        return groups
    if mode == 'custom':
        groups.append(group('[data-testid="custom-source-chooser"]', [
            step('custom-profile', '先選規則來源', 'Choose the rules source first',
                 '明確選擇常規或 CP 規則；這項選擇不會複製舊人選或發布。',
                 'Explicitly select Regular or CP rules. This neither copies old assignees nor publishes anything.'),
            step('custom-start', '開啟設定表單', 'Open the settings form',
                 '按「使用這套規則」，再填寫本次名稱、日期及房間。',
                 'Choose Use these rules, then enter this roster’s name, dates and rooms.', continueHere=True, allowDisabled=True),
            step('custom-reuse-library', '需要時重用設定', 'Reuse settings when needed',
                 '亦可明確帶入已儲存設定；仍需重新核對本次日期、人選及不可當值資料。',
                 'You may explicitly reuse saved settings, but must review this activity’s dates, people and unavailability again.'),
        ]))
    if mode in {'cp', 'custom'}:
        groups += [
            group('[data-testid="cp-review-summary"]:not(:empty)', [
                step('cp-review-summary', '核對設定摘要', 'Review the settings summary',
                     '摘要來自目前表單；再改日期、房間或時段，必須重新核對。',
                     'The summary reflects the current form. Changes to dates, rooms or hours require another review.'),
                step('cp-date-summary', '實際當值日期', 'Actual duty dates',
                     '核對真正加入的日期；期間開始及結束本身不代表每天都有當值。',
                     'Check the dates actually added. The start and end of a period do not assign a duty to every day.'),
                step('cp-generate', '只生成草稿', 'Create a draft only',
                     '生成後開啟草稿，核對安排及儲存；發布是另一個確認步驟。',
                     'After generation, open the draft to review and save. Publication is a separate confirmation step.', continueHere=True, allowDisabled=True),
            ]),
            group('[data-testid="cp-form"]', [
                step('cp-start', '設定這次期間', 'Set this activity’s period',
                     '選擇本次開始與結束日期；自訂表也要填寫清楚名稱。',
                     'Set the start and end dates. A custom roster also needs a clear name.'),
                step('cp-date', '加入實際日期', 'Add actual dates',
                     '在這裏選擇日期後按「加入日期」，或直接在月曆選取；可在日期摘要核對。',
                     'Choose a date here and select Add date, or select dates on the calendar. Check your dates in the summary.', continueHere=True),
                step('cp-confirm-rooms', '核對房間與時段', 'Check rooms and hours',
                     '填寫各崗位房間、人數及服務時段，並由你確認。',
                     'Enter the rooms, staffing and service interval, then confirm them yourself.'),
                step('cp-review-settings', '先核對摘要', 'Review the summary first',
                     '按「核對設定摘要」；如有缺失或無效欄位，先處理提示。',
                     'Choose Review settings summary. Resolve any missing or invalid fields shown.', continueHere=True),
            ]),
        ]
    else:
        groups += [
            group('[data-testid="dated-open-draft"]', [
                step('dated-generation-receipt', '核對生成結果', 'Read the generation result',
                     '核對草稿版號及備份狀態；生成草稿不等於發布。',
                     'Check the draft version and backup status. Creating a draft is not publication.'),
                step('dated-week', '保留這次週次', 'Keep this week’s context',
                     '確認生成的是你剛選的一週，不必重複生成。',
                     'Confirm this is the week you selected. Do not generate it again.'),
                step('dated-open-draft', '接續編輯與核對', 'Continue editing and review',
                     '開啟草稿，核對各項當值及空缺。',
                     'Open the saved draft and review its assignments and vacancies.', continueHere=True),
            ]),
            group('[data-testid="dated-week"]', [
                step('dated-week', '選擇當值週次', 'Choose the duty week',
                     '選擇這份常規表的週一；日期識別本次草稿，不只依靠版號。',
                     'Choose the Monday for this Regular roster. Dates identify the draft, not just its version.'),
                step('dated-generation-options', '按需要核對選項', 'Review options when needed',
                     '停開日、房間、人數及開放時段在這裏；教學不會替你修改設定。',
                     'Review closures, rooms, staffing and hours here. The tour never changes these settings for you.'),
                step('dated-generation-summary', '核對目前摘要', 'Check the current summary',
                     '摘要列出週次、規則與停開日期；處理有提示的衝突後才繼續。',
                     'The summary shows the week, rules and closures. Resolve any displayed conflicts before continuing.'),
                step('dated-generate', '明確生成草稿', 'Generate a draft explicitly',
                     '按「生成草稿」建立可核對版本；之後再編輯、儲存及明確發布。',
                     'Choose Generate draft to create a reviewable version, then edit, save and explicitly publish.', continueHere=True, allowDisabled=True),
            ]),
        ]
    return groups
