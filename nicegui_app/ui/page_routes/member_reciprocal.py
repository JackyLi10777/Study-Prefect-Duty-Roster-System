"""First-cover form and restricted outstanding-obligation views."""
from roster_policy.configurable import parse_business_id
from uuid import uuid4
from nicegui_app.ui.search_suggestions import attach_loaded_suggestions
from nicegui_app.ui.collaboration_policy_labels import missing_policy_settings
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.person_labels import person_label
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui_app.ui.inbox_navigation import InboxOrigin, inbox_task_link, open_exchange_result
from nicegui_app.ui.member_workflow_tour import unavailable_duty
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.i18n import t
from nicegui_app.ui.date_display import history_time_text
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.workflow_navigation import page_shortcuts, render_task_navigation
from roster_policy.configurable import BusinessId
from nicegui_app.ui.member_exchange_workbench import (
    recheck_request,
    review_problem, review_failure, duty_context, exchange_chrome, has_cover_candidates, request_chrome, request_method_switch, source_view,
)
from .member_availability import _pager
from .member_exchanges import duty_label, proposal_view, status_label


def _recorded_duty(duty, heading, *, recorded=None):
    item = duty["assignment"]
    day, hours, post, room = duty_context(item)
    with ui.element("section").classes("return-duty-record"):
        ui.label(heading).classes("return-duty-label")
        ui.label(f"{day} · {hours}").classes("return-duty-time")
        ui.label(" · ".join(filter(None, (post, room, item["name"]))))
        version = f"v{duty['version']}"
        zone = duty.get("timezone")
        if recorded:
            version += " · " + history_time_text(recorded)
        elif zone and zone != "Asia/Hong_Kong":
            version += " · " + zone
        ui.label(version).classes("return-duty-meta")


def terms_view(terms, *, historical=False, heading=True, post_labels=None, post_labels_zh=None):
    if heading:
        ui.label(L("原先約定的補當值條件", "Original return-cover terms") if historical else L("補當值條件", "Return-cover terms")).classes("font-semibold")
    from nicegui_app.ui.date_display import date_range_text
    ui.label(date_range_text(terms['startDate'], terms['endDate']))
    ui.label(f"{terms['serviceStart']}–{terms['serviceEnd']}")
    ui.label(" · ".join(business_label(parse_business_id(post), (post_labels or {}).get(post), (post_labels_zh or {}).get(post)) for post in terms["posts"])).style("overflow-wrap:anywhere")
    if historical:
        ui.label({"AGREED_BOUNDS": L("雙方已同意在上述範圍內安排補當值。", "Both members agreed to a return duty within these limits."),
            "EXACT_CONFIRMATION": L("約定方式：每次安排須經雙方確認。", "Original consent: both parties confirm the concrete arrangement separately."),
            "BOUNDS_AND_EXACT": L("約定方式：雙方確認日期和崗位後才可安排。", "Both members must agree on the date and post within these limits.")}[terms["consentMode"]])
        return
    ui.label({"AGREED_BOUNDS": L("同意以上範圍後，仍須另行安排補當值。", "Consent to these explicit bounds; no return duty is scheduled yet."),
        "EXACT_CONFIRMATION": L("選好補當值的日期和崗位後，雙方仍須再次確認。", "Both parties must confirm the exact return duty once known."),
        "BOUNDS_AND_EXACT": L("同意以上範圍後，雙方仍須確認具體的補當值安排。", "These bounds apply and both parties must still confirm the exact return duty.")}[terms["consentMode"]])


def obligation_status(value):
    return {"WAITING_RETURN": L("待安排補當值", "Return duty not yet arranged"),
        "RETURN_PROPOSED": L("補當值申請處理中，尚未生效", "Return request in progress; arrangement not yet effective"),
        "RETURN_EFFECTIVE": L("已安排補當值，待核對完成情況", "Return duty arranged; completion not yet recorded"),
        "NEEDS_COORDINATION": L("安排已改變，需要協調", "Arrangements changed; coordination needed"),
        "FULFILLED": L("已記錄完成補當值", "Return completion recorded"), "UNFULFILLED": L("Head 已記錄這次補當值未完成", "Head recorded return duty not completed"),
        "WAIVED": L("已豁免補當值", "Return duty waived"), "CANCELLED": L("已恢復雙方原有當值，毋須補當值", "Both parties’ original duties restored; no return duty owed")}[value]


def head_exception_form(portal, item, reload, receipt, client, mutation):
    ui.label(L("Head 例外處理", "Head exception handling")).classes("font-semibold")
    choices = {"record_non_fulfilment": L("記錄未完成補當值", "Record non-fulfilment")}
    if item["exception"]:
        choices["correct_exception"] = L("更正紀錄，重新按更表核對補當值", "Correct the record and resume roster-based return checks")
    choice = ui.radio(choices, value=None).props("data-testid=obligation-head-action")
    reason = ui.textarea(L("例外或更正原因（選填）", "Exception or correction reason (optional)")).props("autogrow maxlength=1000 data-testid=obligation-head-reason").classes("w-full")
    consent = ui.checkbox(L("我已核對這次補當值及以上決定", "I reviewed this obligation and decision"), value=False).classes("min-h-11").props("data-testid=obligation-head-consent")
    busy, pending = False, None
    def changed():
        nonlocal pending
        if not busy and mutation.alive():
            pending = None
            consent.set_value(False)
    async def save():
        nonlocal busy, pending
        if busy or mutation.blocked() or choice.is_deleted:
            return
        if not choice.value or not consent.value:
            receipt.set_text(L("請選擇決定並確認。", "Choose a decision and confirm."))
            return
        busy = True
        for element in (choice, reason, consent, button):
            element.disable()
        pending = pending or "obligation-head:"+uuid4().hex
        try:
            async def presented(result):
                await client.run_javascript("document.querySelector('[data-testid=obligation-head-receipt]')?.focus({preventScroll:true})")
                if mutation.alive() and result["backupStatus"] != "pending":
                    await reload()
            await mutation.submit(portal.correct_reciprocal_obligation, (item["id"],), dict(
                expected_version=item["version"], action=choice.value, reason=reason.value or "",
                confirmed=True, command_id=pending), expected={"kind": "obligation"}, after=presented,
                result_path="/members/head/reciprocal/")
        finally:
            busy = False
            mutation.controls((choice, reason, consent, button), submit=(consent, button))
    choice.on_value_change(lambda _: changed())
    reason.on_value_change(lambda _: changed())
    button = ui.button(L("確認儲存決定", "Confirm and save decision"), on_click=save).classes("min-h-11").props("data-testid=obligation-head-submit")


@ui.page("/members/reciprocal/new")
async def new_cover(publication: str = "", date: str = "", post: str = "", index: int = 0, version: int = 0):
    title = t("member_request_cover_with_return")
    with surface(title) as protected:
        receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=cover-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value.get("proposal", {}).get("kind")), test_id="cover", concise=True, retry_backup=True, receipt_feedback=True)
        request_chrome(protected, title)
        try:
            portal = get_member_portal()
            source = {"date": date, "post": post, "seatIndex": index}
            choices = await run.io_bound(lambda: portal.reciprocal_choices(publication, source))
            ready = await run.io_bound(portal.readiness)
            if not mutation.alive():
                return
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            if not mutation.alive():
                return
            unavailable_duty(L("請返回「我的當值」，選擇需要代崗的當值。", "Go back to My duties and choose the duty you need covered."))
            return
        if version and version != choices["version"]:
            unavailable_duty(L("這張更表已更新，請從「我的當值」核對目前安排。",
                               "This roster has changed. Check your current assignment in My duties."))
            return
        with ui.column().classes("w-full") as editor:
            source_view(choices["source"])
            method_fields = []
            busy = False
            request_method_switch(portal, mutation, 'reciprocal', publication, source, lambda: choices['version'],
                                  method_fields, lambda: busy)
            if ready["reciprocal"]:
                unavailable_duty(L("Head 尚需設定：", "Head setup required: ") + missing_policy_settings(ready["reciprocal"]))
                return
            if not has_cover_candidates(choices):
                return
            ui.label(L("選擇代崗人選，再填寫你可以補當值的日期、時段和崗位。代崗生效後，你須替對方當值一次。",
                       "Choose a prefect and specify the dates, times and posts you can offer. You owe a return duty once cover takes effect."))
            search = ui.input(L("搜尋當日沒有當值的成員", "Search members without a duty that day")).props("clearable maxlength=100 data-testid=cover-search").classes("w-full")
            offer_names, clear_suggestions = attach_loaded_suggestions(search)
            selection = ReferenceSearchSelect(
                {item["id"]: person_label(item["name"], match_code=item.get("matchCode")) for item in choices["items"]},
                label=L("代崗成員（必選）", "Covering member (required)"), reference=None, with_input=False).classes("w-full").props("data-testid=cover-recipient")
            empty = unavailable_duty(L("找不到符合搜尋條件的風紀。請更改或清除搜尋字詞。", "No matching prefects. Change or clear your search."), alert=False)
            empty.set_visibility(False)
            candidates = ui.row().classes("w-full")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3").props("data-testid=cover-return-dates"):
                start = ui.input(L("最早補當值日期（必填）", "Earliest return date (required)")).props("type=date data-testid=cover-start").classes("w-full min-w-0")
                end = ui.input(L("最遲補當值日期（必填）", "Latest return date (required)")).props("type=date data-testid=cover-end").classes("w-full min-w-0")
            ui.label(L("可補當值的崗位（至少一項）", "Acceptable return posts (at least one)"))
            posts = {}
            with ui.column().classes("w-full gap-1"):
                for value in choices["posts"]:
                    posts[value] = ui.checkbox(business_label(parse_business_id(value), choices.get("postLabels", {}).get(value), choices.get("postLabelsZh", {}).get(value)), value=False).classes("min-h-11").props(f"data-testid=cover-post-{value}")
            with ui.element("div").classes("w-full grid grid-cols-1 sm:grid-cols-2 gap-3"):
                service_start = ui.input(L("補當值最早開始時間（必填）", "Earliest return start time (required)")).props("type=time data-testid=cover-service-start").classes("w-full min-w-0")
                service_end = ui.input(L("補當值最遲結束時間（必填）", "Latest return end time (required)")).props("type=time data-testid=cover-service-end").classes("w-full min-w-0")
            reason = ui.textarea(L("原因（雙方及 Head 可見，必填）", "Reason (visible to both parties and Head; required)")).props("autogrow maxlength=1000 data-testid=cover-reason").classes("w-full")
            preview = ui.column().classes("w-full gap-2").props("data-testid=cover-preview")
            consent = ui.checkbox(L("我同意這次代崗及以上補當值條件", "I explicitly consent to the cover and return terms above"), value=False).classes("min-h-11").props("data-testid=cover-consent")
            consent.set_visibility(False)
        pending, generation = None, 0
        proposal_revision = 0
        controls = [selection, start, end, service_start, service_end, reason, consent, search, *posts.values()]
        method_fields.extend(controls)
        def update_action():
            if not mutation.alive():
                return
            button.set_enabled(button.visible and not busy and not mutation.blocked() and bool(selection.options)
                               and (pending is None or consent.value is True))

        def invalidate():
            nonlocal pending, proposal_revision
            if mutation.blocked() or not button.visible:
                return
            proposal_revision += 1
            pending = None
            consent.set_value(False)
            consent.set_visibility(False)
            preview.clear()
            button.set_text(L("核對代崗與補當值條件", "Review cover and return terms"))
            update_action()

        async def load_candidates(page=1):
            nonlocal generation
            if busy or not button.visible or mutation.blocked():
                clear_suggestions()
                return
            generation += 1
            turn, term = generation, search.value or ""
            try:
                data = await run.io_bound(portal.reciprocal_choices, publication, source, query=term, page=page)
                if turn != generation or term != (search.value or "") or busy or mutation.blocked():
                    return
                if term.strip() and data["version"] == choices["version"]:
                    offer_names(term, [item["name"] for item in data["items"]])
                else:
                    clear_suggestions()
                # Keep unsaved recipient selection while browsing another page.
                options = {item["id"]: person_label(item["name"], match_code=item.get("matchCode")) for item in data["items"]}
                if selection.value in selection.options:
                    options.setdefault(selection.value, selection.options[selection.value])
                selection.set_options(options)
                empty.set_visibility(not options)
                update_action()
                candidates.clear()
                with candidates:
                    _pager(data, load_candidates, prefix="cover-people")
            except PermissionError:
                clear_suggestions()
                mutation.deny()
            except Exception:
                if turn == generation:
                    clear_suggestions()
                    mutation.note(L("未能更新候選；已填內容保留。", "Candidates could not refresh; your input is retained."))
        def submitted(result):
            editor.set_visibility(False)
            open_exchange_result(result)

        async def save():
            nonlocal pending, busy
            if busy or not button.visible or mutation.blocked():
                return
            busy = True
            clear_suggestions()
            for control in (*controls, button):
                control.disable()
            try:
                terms = {"startDate": start.value or "", "endDate": end.value or "", "posts": [p for p, c in posts.items() if c.value],
                    "serviceStart": service_start.value or "", "serviceEnd": service_end.value or ""}
                if not selection.value:
                    review_problem(mutation, L("請選擇代崗成員。", "Choose a Study Prefect to cover your duty.") if (reason.value or "").strip() else
                        L("請選擇代崗成員並填寫原因。", "Choose the counterpart and provide a reason."))
                    return
                if not (reason.value or "").strip():
                    review_problem(mutation, L("請填寫原因。", "Enter a reason."))
                    return
                if not terms["startDate"] or not terms["endDate"]:
                    review_problem(mutation, L("請填寫最早和最遲補當值日期。", "Enter both return dates."))
                    return
                if terms["startDate"] <= date:
                    review_problem(mutation, L("最早補當值日期須在代崗日之後。", "Choose a return date after the duty being covered."))
                    return
                if terms["endDate"] < terms["startDate"]:
                    review_problem(mutation, L("最遲補當值日期不可早於開始日期。", "The last return date cannot be before the first."))
                    return
                if not terms["posts"]:
                    review_problem(mutation, L("請選擇至少一個可補當值的崗位。", "Choose at least one post for your return duty."))
                    return
                if not terms["serviceStart"] or not terms["serviceEnd"] or terms["serviceStart"] >= terms["serviceEnd"]:
                    review_problem(mutation, L("請填寫補當值時段，結束時間須遲於開始時間。", "Enter a return time window that ends after it starts."))
                    return
                if pending is None:
                    revision = proposal_revision
                    result = await run.io_bound(lambda: portal.preview_reciprocal_cover(publication, source, selection.value, terms, expected_version=choices["version"]))
                    if mutation.blocked() or revision != proposal_revision:
                        return
                    mutation.note('')
                    pending = (result, "cover-submit:"+uuid4().hex)
                    consent.set_value(False)
                    consent.set_visibility(True)
                    with preview:
                        proposal_view(result, timezone=ready.get("timezone"))
                        ui.label(L("尚未送出。當值安排維持不變。", "Not submitted; no duty or obligation has changed."))
                    button.set_text(L("確認並邀請對方", "Confirm and invite counterpart"))
                    return
                if consent.value is not True:
                    review_problem(mutation, L("請先核對並明確同意。", "Review and explicitly consent first."))
                    return
                await mutation.submit(portal.submit_reciprocal_cover, (publication, source, selection.value, terms), dict(
                    expected_version=choices["version"], preview_fingerprint=pending[0]["fingerprint"],
                    request_reason=reason.value, confirmed=True, command_id=pending[1]),
                    expected={"kind": "submission", "proposal": pending[0]},
                    after=submitted)
                if mutation.did_not_commit():
                    invalidate()
                    await recheck_request(portal, mutation, publication, source, choices["version"], button, preview)
            except PermissionError:
                mutation.deny()
            except Exception as error:
                if isinstance(error, WorkflowConflictError) and await recheck_request(
                        portal, mutation, publication, source, choices["version"], button, preview, rejected=False):
                    return
                review_problem(mutation, review_failure(error, cover=True))
            finally:
                busy = False
                mutation.controls(controls, submit=controls)
                update_action()
        with editor:
            button = ui.button(L("核對代崗與補當值條件", "Review cover and return terms"), on_click=save).classes("min-h-11").props("data-testid=cover-submit")
        for control in (selection, start, end, service_start, service_end, reason, *posts.values()):
            control.on_value_change(lambda _: invalidate())
        consent.on_value_change(lambda _: update_action())
        update_action()
        search.on_value_change(lambda _: load_candidates())
        with candidates:
            _pager(choices, load_candidates, prefix="cover-people")


async def obligations(*, head=False, identity=None):
    title = L("補當值紀錄", "Return-cover obligations") if head else t("member_return_duty_progress")
    with surface(title) as protected:
        inbox = InboxOrigin.from_task()
        exchange_chrome(protected, title, (
            (L("調更審批", "Exchange review"), "/members/head/exchanges") if head else (L("我的當值", "My duties"), "/members"),
            (L("代崗與補當值說明", "Cover and return guide"), "/members/help#return-cover"),
        ))
        receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=obligation-head-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: obligation_status(value["status"]), test_id="obligation-head", concise=True, retry_backup=True)
        client = ui.context.client
        if not head and identity is None:
            render_task_navigation((
                ('requests', t("member_exchange_requests_and_replies"), '/members/exchanges'),
                ('reciprocal', title, '/members/reciprocal'),
            ), current='reciprocal', label=L('調更與補當值', 'Duty changes and return duties'),
                test_id='member-collaboration-tasks')
        body = ui.column().classes("w-full gap-3")
        async def load(page=1):
            if not mutation.alive() or mutation.unresolved():
                return
            try:
                portal = get_member_portal()
                data = await run.io_bound(lambda: {"items": [portal.reciprocal_obligation(identity, head=head)]} if identity else portal.reciprocal_obligations(page=page, head=head))
            except PermissionError:
                mutation.deny()
                return
            except Exception:
                mutation.note(L("未能更新補當值進度。請重新載入。", "The obligation could not refresh; the previous view may be stale."))
                return
            if not mutation.alive() or mutation.unresolved() or any(not mutation.projection_ready(item) for item in data["items"]):
                return
            mutation.projection_loaded()
            body.clear()
            with body:
                for item in data["items"]:
                    with ui.element("article").classes("return-duty").props("data-testid=reciprocal-obligation"):
                        ui.label(obligation_status(item["status"])).classes("return-duty-status").props(
                            "role=heading aria-level=2 data-testid=reciprocal-status")
                        ownership = item.get("ownership")
                        if item["status"] not in {"WAIVED", "CANCELLED", "FULFILLED"}:
                            if item["role"] == "obligor":
                                ui.label(L("由你補當值", "You are providing cover in return")).classes("return-duty-owner")
                                if (item["status"] == "WAITING_RETURN" and not item["returnRequestId"]
                                        and not item["returnArrangement"] and not item["waiverRequestId"]
                                        and not (ownership and ownership["blockers"])):
                                    ui.label(L("等候對方提出日期", "Wait for the other member to suggest a date."))
                            elif item["role"] == "entitled":
                                ui.label(L("由對方補當值", "The other member will cover your duty")).classes("return-duty-owner")
                        if ownership and ownership["version"]:
                            ui.label(L("目前當事人（經身份更正）：", "Current parties (identity corrected): ")
                                + " → ".join(ownership["names"])).props("data-testid=obligation-current-owners").style("overflow-wrap:anywhere")
                            ui.label(L("原申請與同意證據保留；新操作仍需目前當事人同意。", "Original requests and consent are retained; new actions require the current parties' consent.")).classes("text-sm")
                        if ownership and ownership["blockers"]:
                            ui.label(L("其中一方暫時無法使用帳戶，請聯絡 Head 核對。原有安排保留，系統不會自動確認或豁免補當值。",
                                "A current party's account is unavailable. Ask the Head to coordinate binding review; the obligation remains open without assumed consent or automatic waiver.")).props("role=alert data-testid=ownership-account-blocker")
                        if item["returnArrangement"]:
                            _recorded_duty(item["returnArrangement"], L("已發布的補當值安排", "Published return duty"))
                        can_plan = item["status"] in {"WAITING_RETURN", "NEEDS_COORDINATION", "UNFULFILLED"}
                        can_view = item["returnRequestId"] and (head or item["returnRequestReadable"])
                        can_offer = item["role"] == "entitled" and (item["canReproposeReturn"] or
                            (can_plan and not item["returnRequestId"] and not item["returnArrangement"]))
                        if can_plan or can_view or can_offer:
                            with page_shortcuts(L("安排補當值", "Arrange return duty")):
                                if can_offer:
                                    inbox_task_link(inbox, L("選一更讓對方接替", "Choose a duty for the other member"),
                                        "/members/reciprocal/"+item["id"]+"/return").props("data-testid=reciprocal-propose-return")
                                if can_plan:
                                    inbox_task_link(inbox, L("查看草稿中可補當值的更次", "Find duties for a return in draft rosters"),
                                        ("/members/head/reciprocal/" if head else "/members/reciprocal/")+item["id"]+"/planning").classes("min-h-11").props("data-testid=reciprocal-draft-planning")
                                if can_view:
                                    inbox_task_link(inbox, L("查看補當值申請", "View return request"),
                                        ("/members/head/exchanges/" if head else "/members/exchanges/")+item["returnRequestId"]).classes("min-h-11").props("data-testid=reciprocal-return-request")
                        with ui.element("div").classes("return-duty-context"):
                            _recorded_duty(item["firstCover"], L("原代崗安排", "Original cover"), recorded=item["createdAt"])
                            with ui.element("section").classes("return-duty-terms"):
                                terms_view(item["terms"], historical=True, post_labels=item.get("postLabels"),
                                    post_labels_zh=item.get("postLabelsZh"))
                        if item.get("returnDisposition") and item["returnDisposition"].get("blockers"):
                            ui.label(L("目前有多更當值，請先核對哪一更用作補當值。系統不會自動選取。",
                                "Multiple current duties require responsibility review; none is selected automatically.")).props("role=alert")
                            for duty in item["returnDisposition"]["currentResponsibilities"]:
                                ui.label(duty_label(duty["assignment"])).style("overflow-wrap:anywhere")
                        if item["exception"]:
                            ui.label(L("Head 例外：", "Head exception: ")+(item["exception"]["evidence"]["reason"] or L("未填寫原因", "No reason provided"))).style("overflow-wrap:anywhere").props("data-testid=obligation-exception")
                        if item["waiver"]:
                            if item["waiver"]["basis"] == "system_administrator_override":
                                ui.label(L("已獲行政豁免，未記作雙方同意。", "Administrative waiver. Mutual consent was not recorded."))
                            elif item["waiver"]["basis"] == "team_head_departure_waiver":
                                ui.label(L("本隊 Head 離隊行政豁免；不是雙方同意，也不是一般豁免權限。", "Own-team Head departure waiver; not bilateral consent or general waiver authority."))
                            ui.label(L("豁免原因：", "Waiver reason: ")+(item["waiver"]["evidence"]["reason"] or L("未填寫原因", "No reason provided"))).style("overflow-wrap:anywhere").props("data-testid=obligation-waiver")
                            ui.label(L("這不是已履行；原代崗歷史及已發布當值保留。", "This is not fulfilment; original cover history and published duties remain."))
                        if item["restoration"]:
                            inbox_task_link(inbox, L("查看雙方恢復申請及結果", "View bilateral restoration and outcome"),
                                ("/members/head/exchanges/" if head else "/members/exchanges/")+item["restoration"]["id"]).classes("min-h-11").props("data-testid=obligation-restoration")
                        if item["waiverRequestId"]:
                            inbox_task_link(inbox, L("查看待處理豁免提案", "View pending waiver proposal"),
                                ("/members/head/exchanges/" if head else "/members/exchanges/")+item["waiverRequestId"]).classes("min-h-11").props("data-testid=obligation-waiver-request")
                        elif not head and item["status"] not in {"FULFILLED", "WAIVED", "CANCELLED"}:
                            inbox_task_link(inbox, L("與對方商議豁免補當值", "Propose waiver with the counterpart"),
                                "/members/reciprocal/"+item["id"]+"/waiver").classes("min-h-11").props("data-testid=obligation-propose-waiver")
                        if item["settlement"]:
                            evidence = item["settlement"]["evidence"]
                            with ui.expansion(L("系統如何記錄補當值進度", "How fulfilment was recorded")).classes("w-full"):
                                ui.label(L("系統按當時已發布的更表記錄履行情況。實際出席須另行核對，現行結果見上方狀態。", "The system recorded fulfilment from the roster in effect at the time. Attendance is verified separately. See the status above for the current outcome."))
                                ui.label(L("服務結束：", "Service end: ")+history_time_text(evidence["evaluatedEnd"]))
                                ui.label(L("實際處理：", "Processed: ")+history_time_text(evidence["processedAt"]))
                                ui.label(L("當時的更表版本", "Roster version at the time") + f" v{evidence['effectiveVersion']}")
                        elif item["status"] == "RETURN_EFFECTIVE" and item["dueAt"] and not item["exception"]:
                            ui.label(L("補當值時段結束後，系統會按更表更新完成狀態。", "The system updates fulfilment automatically after the return duty ends."))
                        if item.get("returnConfirmationClosed"):
                            ui.label(L("已過重新確認期限。如需跟進這項補當值安排，請聯絡 Head。" if not head else "已過重新確認期限，請與雙方核對補當值安排。",
                                       "The confirmation deadline has passed. Contact the Head for help." if not head else
                                       "The confirmation deadline has passed. Check the return duty with both members.")).props(
                                "data-testid=return-disposition")
                        elif item["returnDisposition"]:
                            ui.label(L("原先負責補當值的成員已毋須負責該更。原有發布及同意紀錄會保留。", "The previous return is no longer assigned to its provider; original publication and consent history remain.")
                                if item["returnDisposition"]["state"] == "RETIRED" else
                                L("原先負責補當值的成員當日仍有當值。請先核對原安排，避免重複安排。", "The provider still has a duty on that date. Review that arrangement instead of adding another return.")).props("data-testid=return-disposition")
                        if not head and item["canReconfirmReturn"]:
                            inbox_task_link(inbox, L("雙方重新核對補當值安排", "Reconfirm the existing return together"),
                                "/members/reciprocal/"+item["id"]+"/confirm-return").classes("min-h-11").props("data-testid=reciprocal-confirm-return")
                        if head or item["originalRequestReadable"]:
                            inbox_task_link(inbox, L("查看原始申請及同意", "View original request and consent"), ("/members/head/exchanges/" if head else "/members/exchanges/")+item["id"]).classes("min-h-11")
                        if not head and item["role"] != "head" and item["status"] in {"WAITING_RETURN", "RETURN_PROPOSED", "RETURN_EFFECTIVE", "UNFULFILLED", "NEEDS_COORDINATION"}:
                            inbox_task_link(inbox, L("核對雙方恢復安排", "Review restoration with current parties"),
                                "/members/reciprocal/"+item["id"]+"/reversal").classes("min-h-11").props("data-testid=reciprocal-restoration")
                        if not identity:
                            ui.link(L("查看補當值詳情", "View return duty details"), ("/members/head/reciprocal/" if head else "/members/reciprocal/")+item["id"]).classes("min-h-11")
                        if identity:
                            if head and item["status"] not in {"WAIVED", "CANCELLED"}:
                                head_exception_form(portal, item, load, receipt, client, mutation)
                            from nicegui_app.ui.exchange_timeline import return_event_label
                            with ui.expansion(L("處理紀錄", "Event history")).classes("w-full"):
                                for event in item["events"]:
                                    with ui.element("div").classes("return-duty-event"):
                                        ui.label(return_event_label(event))
                                        ui.label(f"{history_time_text(event['createdAt'])} · v{event['version']}").classes("return-duty-meta")
                                    if event.get("returnRequestId"):
                                        inbox_task_link(inbox, L("查看原來的補當值提案及收據", "View this return's proposal and receipt"),
                                            ("/members/head/exchanges/" if head else "/members/exchanges/")+event["returnRequestId"]).classes("min-h-11").props("data-testid=return-history-link")
                if not data["items"]:
                    ui.label(L("目前沒有補當值紀錄。", "There are no pending or recorded return duties.")).props("role=status tabindex=-1 data-testid=reciprocal-list-empty")
                if not identity:
                    _pager(data, load, prefix="reciprocal-list")
        await load()


@ui.page("/members/reciprocal")
async def own_obligations():
    from nicegui_app.ui.trial_navigation import register_page_leave_guard
    # Only the list route owns this marker; obligation details keep their guard.
    register_page_leave_guard(lambda: True)
    await obligations()


@ui.page("/members/reciprocal/{identity}")
async def own_obligation(identity: str):
    await obligations(identity=identity)


@ui.page("/members/head/reciprocal")
async def head_obligations():
    await obligations(head=True)


@ui.page("/members/head/reciprocal/{identity}")
async def head_obligation(identity: str):
    await obligations(head=True, identity=identity)
