"""One foreground read at a time; refresh never dispatches a command."""
from pathlib import Path
import re

from nicegui import app, run, ui
from nicegui.element import Element

from nicegui_app.ui.i18n import ZH_HK, current_locale
from nicegui_app.ui.i18n_catalog.weekly import MESSAGES as WEEKLY_MESSAGES
from nicegui_app.ui.business_labels import business_label
from roster_policy.configurable import BusinessId


def labels():
    # One locale resolution for this label projection; never cache identity or data.
    use_chinese = current_locale() == ZH_HK
    wording = {key: zh if use_chinese else en for key, zh, en in (
        ("listView", "清單", "List"), ("calendarView", "月曆", "Calendar"),
        ("dutyView", "當值檢視", "Duty view"),
        ("calendarTitle", "個人當值月曆", "Personal duty calendar"),
        ("calendarPrevious", "上月", "Previous month"), ("calendarNext", "下月", "Next month"),
        ("calendarToday", "返回本月", "This month"), ("calendarMonth", "當值月份", "Duty month"),
        ("calendarOne", "1 項當值", "1 duty"), ("calendarCount", "項當值", "duties"),
        ("calendarEmpty", "這天沒有當值安排。", "You have no published duty on this day."),
        ("calendarEmptyMonth", "這個月沒有當值安排。", "You have no published duties this month."),
        ("calendarLoading", "正在核對這個月的安排…", "Checking this month's duties…"),
        ("calendarStale", "未能核對這個月的安排。請重試，所選月份及日期會保留。", "Could not check this month. Your selected month and date are kept. Please retry."),
        ("calendarRetry", "重新核對月份", "Refresh month"),
        ("calendarPickMonth", "請先選擇月份。", "Choose a month to begin."),
        ("calendarSeat", "席", "Seat"),
        ("calendarMon", "一", "Mon"), ("calendarTue", "二", "Tue"), ("calendarWed", "三", "Wed"),
        ("calendarThu", "四", "Thu"), ("calendarFri", "五", "Fri"), ("calendarSat", "六", "Sat"), ("calendarSun", "日", "Sun"),
        ("refresh", "重新核對", "Refresh"), ("checking", "正在核對…", "Checking…"),
        ("stale", "暫時未能核對。請保持本頁開啟，重連後再核對安排。", "Unable to check duties. Keep this page open and review the details when reconnected."),
        ("homeRefresh", "重新載入當值", "Refresh duties"),
        ("homeChecking", "正在讀取最新當值…", "Loading current duties…"),
        ("homeChecked", "資料截至", "Data as of"),
        ("homeStale", "未能取得最新當值。現顯示上次資料，請重新載入當值。", "Could not load current duties. The previous data is shown. Refresh duties to try again."),
        ("denied", "登入已失效；受保護內容已移除。", "Access is no longer valid. Protected content removed."),
        ("signIn", "重新登入", "Sign in again"), ("next", "下一次當值", "Next duty"),
        ("inProgress", "當值中", "Duty in progress"),
        ("empty", "目前沒有即將開始或進行中的當值。", "No upcoming or current duties."),
        ("noAssigned", "常規更表已發布，沒有安排你當值。", "The weekly roster is published. You have no assigned duties."),
        ("noPublished", "目前沒有可查看的已發布常規更表。", "No published weekly roster is available yet."),
        ("unknownTime", "學校時區尚未設定，未能判定下一次當值。", "School timezone is not configured; next duty is unknown."),
        ("roster", "最新已發布常規更表", "Latest Published Duty Roster"),
        ("viewRoster", "查看全隊常規更表", "View the team's weekly roster"),
        ("noticeRoster", "常規更表", "Weekly duty roster"),
        ("viewNoticeRoster", "查看全隊安排", "View team roster"),
        ("distribution", "請以網上更表為準。已下載的圖片及 PDF 不會自動更新。", "Check the online roster for updates. Saved images and PDFs stay unchanged."),
        ("shareRoster", "分享更表", "Share roster"),
        ("caption", "預覽群組訊息", "Preview group message"),
        ("captionUpdated", "常規更表已更新", "Updated duty roster"),
        ("hideCaption", "收起訊息", "Hide message"),
        ("groupMessage", "群組訊息", "Group message"),
        ("captionCopy", "複製訊息", "Copy message"),
        ("captionSnapshot", "核對時間", "Checked"),
        ("captionCopyFailed", "請選取以下文字手動複製。", "Select the text below and copy manually."),
        ("captionCopied", "已複製訊息。", "Message copied."),
        ("captionPolicy", "如需 Head 協助調更，須在當值週前的星期六中午十二時前提出。其後請在 WhatsApp 私訊可當值的風紀議定互調，再通知 Head。", "If you need the Head to arrange a change, please ask before 12:00 noon on the Saturday before your duty week. After that, please arrange a swap by private message with another available Study Prefect and inform the Head."),
        ("noRoster", "目前沒有可查看的已發布常規更表。", "No published Regular roster is available."),
        ("requests", "我的申請與回覆", "My requests and replies"), ("noRequests", "目前沒有與你有關的申請。", "There are no requests involving you yet."),
        ("requestProgress", "最近的申請", "Recent requests"),
        ("changeDuty", "調更", "Change duty"),
        ("replyNeeded", "待我回覆", "Awaiting my reply"),
        ("checkingReply", "系統正核對調更申請", "Checking the duty change request"),
        ("viewReply", "查看申請", "View request"),
        ("teamDuties", "全隊當值次數", "Team duties"),
        ("teamPeriod", "近四週", "Last 4 weeks"),
        ("teamSinceTerm", "本學年", "This school year"),
        ("teamDetails", "查看分布", "View breakdown"),
        ("teamHide", "收起分布", "Hide breakdown"),
        ("teamMine", "我", "You"),
        ("teamHeadcount", "人數", "Members"),
        ("teamCount", "當值次數", "Duties"),
        ("teamBasis", "按已發布的常規更表計算，已扣除確認未當值的次數。", "Counts use published weekly rosters for current team members, adjusted for duties not served."),
        ("requestExchange", "調更申請", "Duty change"), ("requestAvailability", "可當值日變更", "Availability change"),
        ("availability", "我的可當值日", "My availability"),
        ("reserved", "已有調更申請；當值責任未改變。", "Exchange pending; your duty remains effective."),
        ("reviewRequest", "查看這項調更申請", "View this duty change request"),
        ("vacant", "空缺", "Vacant"), ("closed", "停開", "Closed"), ("version", "有效版本", "Effective version"),
        ("exception", "當值安排有衝突，管理員已確認。", "An administrator confirmed this duty despite a scheduling conflict."),
        ("assignmentException", "這次屬特別安排。你的可當值日及崗位資格維持不變。", "This exception applies to this duty only. Your usual availability and eligibility have not changed."),
        ("externalHardConflict", "外隊正式當值有待協調的重疊，請聯絡 Head 核對。", "An external duty overlap still needs coordination. Check with your Head."),
        ("externalHardAccepted", "管理員已確認外隊正式重疊，兩邊當值仍然有效。", "An administrator confirmed an external duty overlap. Both duties remain effective."),
        ("externalSoftWarning", "有外隊暫時保留的安排，尚未成為正式當值。", "An external reservation overlaps this duty and is still provisional."),
        ("coordinationIncomplete", "跨隊來源覆蓋未完整，請聯絡 Head 核對。", "Cross-team coverage is incomplete. Check with your Head."),
        ("policy", "網上調更暫未開放，請向 Head 查詢。", "For duty changes, please contact your Head. Online requests are unavailable."),
        ("departed", "目前沒有有效隊籍；自己的已發布責任仍保留。", "No active membership; your existing published duties remain."),
        ("security", "帳戶與登入安全", "Account and sign-in security"),
        ("notifications", "我的通知", "My notifications"), ("unread", "則未讀", "unread"),
        ("head", "Head 協作設定", "Head collaboration settings"), ("headReviews", "Head 調更審核", "Head exchange reviews"),
        ("headObligations", "Head 補當值管理", "Head return-cover obligations"),
        ("reading", "經文閱讀（選讀）", "Optional scripture reading"),
        ("post", "崗位", "Post"), ("date", "日期", "Date"), ("checked", "上次核對", "Last checked"),
        ("allDuties", "顯示更多當值", "Show more duties"), ("nextOnly", "收起其他當值", "Hide other duties"),
        ("emptyCollapsed", "暫時沒有即將開始或進行中的當值。按「顯示更多當值」可查看過往安排。", "No upcoming or current duties. Show more duties to view past duties."),
        ("allDutyHeading", "個人當值清單", "Personal duty list"), ("upcoming", "接下來", "Coming up"),
        ("relatedDuty", "這份更表的當值安排", "Your duties on this roster"),
        ("noticeOffline", "連線中斷。恢復連線後會自動更新當值安排。", "You’re offline. Your duties will update when you reconnect."),
        ("backToDuties", "返回我的當值", "Back to my duties"),
        ("relatedEmpty", "已核對，你在這份更表沒有當值。", "Checked. You have no duties on this roster."),
        ("relatedClosed", "所列日期均已停開，毋須當值。", "All dates on this roster are closed."),
        ("relatedWithdrawn", "這份更表已撤回。", "This roster has been withdrawn."),
        ("relatedUnavailable", "無法查閱這份更表。", "This roster is unavailable to you."),
        ("relatedFailed", "暫時未能讀取這份更表的當值安排。", "Your duties on this roster could not be loaded."),
        ("noticeRetry", "重新載入這份更表的當值", "Refresh my duties on this roster"),
        ("viewCalendarDay", "在月曆查看", "View in calendar"),
        ("returnRosterDuties", "返回這份更表的當值", "Back to my duties on this roster"),
        ("otherTasks", "設定與閱讀", "Settings and reading"),
        ("dutyShortcuts", "調更、補當值與可當值日", "Duty changes, return duties and availability"),
        ("concern", "當值或出席有疑問", "Get help with duty or attendance"),
        ("concernReason", "你想處理甚麼？", "What do you need help with?"),
        ("correction", "請 Head 核對更表安排", "Ask the Head to check roster details"),
        ("correctionRequest", "請 Head 協助核對這項當值的安排。", "Please check the details of this duty."),
        ("attendanceConcern", "請 Head 協助核對出席紀錄", "Ask the Head for help with an attendance record"),
        ("attendanceRequest", "請 Head 協助轉交獲授權人員核對這項當值的出席紀錄。", "Please ask the authorised attendance reviewer to check the record for this duty."),
        ("concernExchange", "申請互調或代崗", "Request a swap or cover"),
        ("concernExchangeHint", "請 Head 協助調更須在當值週前的星期六中午十二時前提出。網上申請另有時限，會在新分頁開啟。", "Ask the Head to arrange a change before 12:00 noon on the Saturday before your duty week. Online requests open in a new tab and have their own deadline."),
        ("concernExchangeClosed", "這個班格目前不能發起調更申請。", "A new swap or cover request is unavailable for this duty."),
        ("concernDetail", "補充內容（選填）", "Additional details (optional)"),
        ("concernDraft", "給 Head 的電郵草稿（尚未發送）", "Email draft for the Head (not sent)"),
        ("concernCopy", "複製草稿", "Copy draft"),
        ("concernCopied", "已複製草稿。", "Draft copied."),
        ("concernCopyManual", "請手動複製已選取的草稿。", "Please copy the selected draft manually."),
        ("concernOpenedVersion", "開啟時版本", "Version when opened"),
        ("concernOriginalNote", "你為原班格輸入的說明（只保留在此頁）", "Your note for the original duty (kept on this page)"),
        ("concernCopyNote", "複製原說明", "Copy original note"),
        ("concernCopiedNote", "已複製原說明。", "Original note copied."),
        ("concernManualNote", "請手動複製已選取的原說明。", "Please copy the selected note manually."),
        ("concernDiscardNote", "清除這段說明", "Discard this note"),
        ("concernRecipient", "當屆 Head 電郵", "Current Head’s email"),
        ("concernCheckContact", "重新核對聯絡資料", "Check contact details again"),
        ("concernContactChanged", "Head 聯絡資料已更改。請先核對收件人；電郵草稿尚未開啟。", "The Head’s contact details have changed. Check the recipient before opening an email draft."),
        ("concernMail", "在電郵程式開啟草稿", "Open a draft in your email app"),
        ("concernNoEmail", "Head 的電郵尚待確認。你可以複製草稿，自行交給當屆 Head。", "The Head's email has not been confirmed. You can copy the draft and give it to the current Head."),
        ("concernChanged", "這個版本的班格已失效，或你已無法取用。請先核對目前安排。", "This version of the duty has changed or is no longer available to you. Check your current duties."),
        ("concernCheck", "核對目前安排", "Check current duties"),
        ("concernCheckFailed", "暫時未能核對班格。", "This duty could not be checked."),
        ("concernClose", "關閉", "Close"),
    )}
    locale = ZH_HK if use_chinese else "en"
    wording.update(swap=WEEKLY_MESSAGES["member_request_swap"][locale],
                   cover=WEEKLY_MESSAGES["member_request_cover_with_return"][locale],
                   oneWayCover=WEEKLY_MESSAGES["member_request_cover_without_return"][locale],
                   exchangeRequests=WEEKLY_MESSAGES["member_exchange_requests_and_replies"][locale],
                   obligations=WEEKLY_MESSAGES["member_return_duty_progress"][locale])
    wording["locale"] = locale
    return wording


def present(snapshot):
    """Labels only; preserve the service projection's explicit field whitelist."""
    from nicegui_app.ui.page_routes.member_exchanges import status_label
    from nicegui_app.ui.page_routes.member_availability import _status
    value = {**snapshot}
    if snapshot.get('membershipActive') is False and not any(snapshot.get(key) for key in (
            'ownDuties', 'requests', 'latestPublishedRoster', 'nextReply', 'checkingReply', 'head')):
        if start := snapshot.get('joiningOn'):
            from nicegui_app.ui.date_display import date_range_text
            day = date_range_text(start, start)
            value['membershipMessage'] = (f'你的隊籍將於{day}生效。' if current_locale() == ZH_HK
                                          else f'You join the team on {day}.')
        else:
            value['membershipMessage'] = ('現時沒有有效的隊籍。' if current_locale() == ZH_HK
                                          else 'You have no active team membership.')
    value["posts"] = {b.value: business_label(b) for b in BusinessId}
    value["requestLabels"] = {
        r["id"]: status_label(r["status"], awaiting_your_reply=r.get("role") == "recipient")
        if r["type"] == "exchange" else _status(r["status"])
        for r in snapshot.get("requests", ())
    }
    return value


_ROSTER_ID = re.compile(r'ROSTER-[a-f0-9]{32}')


async def load_member_home(portal, publication):
    if publication is not None and _ROSTER_ID.fullmatch(publication):
        return await run.io_bound(portal.home_with_notice, publication)
    notice = None if publication is None else {"status": "unavailable"}
    return await run.io_bound(portal.home_snapshot), notice


async def notice_arrangements(portal, publication):
    if not _ROSTER_ID.fullmatch(publication):
        return {"status": "unavailable"}
    try:
        return await run.io_bound(portal.publication_landing, publication)
    except PermissionError:
        raise
    except Exception:
        return {"status": "failed"}


class MemberLive(Element, component="member_live.js"):
    def __init__(self, portal, snapshot, *, home=True, on_change=None, on_stale=None, on_denied=None,
                 presentation=None, projected=None, wording=None, notice_publication=None, notice=None, shell_navigation=False,
                 refresh_due=None):
        if home:
            ui.add_css(Path(__file__).with_name("member_calendar.css").read_text(encoding="utf8"))
        super().__init__()
        self._props.update({"initial": projected if projected is not None else present(snapshot) if home else snapshot,
                            "labels": wording if wording is not None else labels(), "home": home})
        if home:
            from nicegui_app.services.member_communications import configured_member_origin
            self._props['shareOrigin'] = configured_member_origin() or ''
        self._props['trialNavigation'] = bool(getattr(app.state, 'service_weave_owner_trial', None))
        if home:
            self._props['shellNavigation'] = shell_navigation
        if home and notice_publication is not None:
            self._props.update({"noticePublication": notice_publication, "initialNotice": notice})
        if presentation is not None:
            if not home:
                raise ValueError("Initial presentation is limited to Member home")
            self._props["presentation"] = presentation
        self._reading = False
        self._disposed = False
        self._calendar_reading = False
        self.client.on_delete(self.dispose)

        def update_share_target(current, selected):
            # Keep a notice tied to its own roster even when a newer week exists.
            if 'head' in current:
                self._share_head = current['head']
            roster = ((selected or {}).get('roster') if notice_publication is not None
                      else current.get('latestPublishedRoster'))
            target = (roster['scheduleId'], roster['version']) if roster and self._share_head else None
            if target != getattr(self, '_share_target', None):
                self.close_share()
            self._share_target = target

        if home:
            self._share_head = False
            update_share_target(snapshot, notice)

            def share(event):
                if not self._share_target or event.args != list(self._share_target):
                    return
                from nicegui_app.ui.head_sharing import open_group_share
                open_group_share(portal, self, *self._share_target, ready=self.alive,
                                 denied=lambda: self.run_method('deny'))

            self.on("share_roster", share)

        async def refresh(event):
            if not self.alive():
                return
            packet = event.args
            if not isinstance(packet, dict) or type(packet.get("sequence")) is not int:
                return
            if self._reading:
                self.run_method("acknowledge", packet["sequence"], {"status": "stale"})
                return
            self._reading = True
            try:
                current = await run.io_bound(portal.home_revision)
                if not self.alive():
                    return
                changed = current["readVersion"] != packet.get("readVersion")
                if home and changed:
                    if notice_publication is None:
                        snapshot = await run.io_bound(portal.home_snapshot)
                    else:
                        snapshot, selected = await load_member_home(portal, notice_publication)
                    if not self.alive():
                        return
                    current = present(snapshot)
                elif not home and on_change and (changed or packet.get("retry") or (refresh_due and refresh_due())):
                    await on_change(current)
                reply = {"status": "ok", "changed": changed, "snapshot": current}
                if home and notice_publication is not None and (changed or packet.get("checkNotice") is True):
                    reply["notice"] = selected if changed else await notice_arrangements(portal, notice_publication)
                    # Home and selected-notice projections are separate reads. Do
                    # not combine them if publication or membership changed in between.
                    after_notice = await run.io_bound(portal.home_revision)
                    if after_notice["readVersion"] != current["readVersion"]:
                        reply = {"status": "stale"}
                if self.alive():
                    if home and reply['status'] == 'ok' and (changed or 'notice' in reply):
                        update_share_target(current, reply.get('notice'))
                    self.run_method("acknowledge", packet["sequence"], reply)
            except PermissionError:
                self.close_share()
                if self.alive() and on_denied:
                    on_denied()
                if self.alive():
                    self.run_method("acknowledge", packet["sequence"], {"status": "denied"})
            except Exception:
                if self.alive() and on_stale:
                    on_stale()
                if self.alive():
                    self.run_method("acknowledge", packet["sequence"], {"status": "stale"})
            finally:
                self._reading = False
        self.on("refresh", refresh)

        async def calendar(event):
            if not home or not self.alive():
                return
            packet = event.args
            if (type(packet) is not dict or type(packet.get("sequence")) is not int
                    or packet["sequence"] < 1 or type(packet.get("month")) is not str):
                return
            sequence = packet["sequence"]
            if self._calendar_reading:
                self.run_method("calendarAcknowledge", sequence, {"status": "stale"})
                return
            self._calendar_reading = True
            try:
                month = await run.io_bound(portal.duty_month, packet["month"])
                if self.alive():
                    self.run_method("calendarAcknowledge", sequence, {"status": "ok", "snapshot": present(month)})
            except PermissionError:
                if self.alive() and on_denied:
                    on_denied()
                if self.alive():
                    self.run_method("calendarAcknowledge", sequence, {"status": "denied"})
            except Exception:
                if self.alive():
                    self.run_method("calendarAcknowledge", sequence, {"status": "stale"})
            finally:
                self._calendar_reading = False
        self.on("calendar", calendar)

        async def duty_concern(event):
            from nicegui_app.services.member_home import read_duty_concern
            packet = event.args
            if not home or not self.alive() or type(packet) is not dict or type(packet.get("sequence")) is not int:
                return
            try:
                result = await run.io_bound(read_duty_concern, portal, packet.get("publication"),
                                            packet.get("seat"), packet.get("version"))
            except PermissionError:
                result = {"status": "denied"}
            except Exception:
                result = {"status": "failed"}
            if self.alive():
                self.run_method("concernAcknowledge", packet["sequence"], result)
        self.on("duty_concern", duty_concern)

    def alive(self):
        return not self._disposed and not self.is_deleted

    def close_share(self):
        close = getattr(self, '_head_export_cleanup', None)
        if close:
            close()

    def dispose(self):
        self._disposed = True
        self.close_share()
