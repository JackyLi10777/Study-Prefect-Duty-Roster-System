"""Explicit departure choices with one reviewed atomic command or independent end."""
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.backup_presentation import backup_label
from uuid import uuid4
from copy import deepcopy
from urllib.parse import urlencode
from nicegui_app.ui.account_mutation import AccountMutation
from nicegui_app.ui.reviewed_mutation_receipts import departure_receipt_matches
from nicegui import ui, run
from nicegui_app.runtime import get_member_portal
from nicegui_app.services.member_exchange_validation import seat
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.person_labels import class_detail, person_label, person_options
from nicegui_app.ui.reference_details import reference_details
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui_app.ui.trial_navigation import guarded_navigation_link
from nicegui_app.ui.workflow_navigation import render_page_shortcuts
from .member_reciprocal import obligation_status


_DEPARTURES = "/members/head/departures"


@ui.page(_DEPARTURES)
async def departure_page(identity: str = ""):
    title = L("離隊及後續安排", "Departure and remaining responsibilities")
    with surface(title) as protected:
        ui.label(title).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        render_page_shortcuts(((L("返回個人設定", "Back to personal settings"), "/members/security"),),
            label=L("離隊相關入口", "Departure shortcuts"))
        try:
            service = get_member_portal().departures()
            initial = await run.io_bound(service.page, membership_id=identity or None)
        except PermissionError:
            if not protected.is_deleted:
                ui.label(L("只有現任 Head 可處理離隊安排。", "Only a current Head can manage departures.")).props("role=alert data-testid=departure-denied")
            return
        except ValueError:
            if not protected.is_deleted:
                ui.label(L("此隊籍連結無效。", "This membership link is invalid.")).props("role=alert")
                ui.link(L("搜尋有權查看的隊籍", "Search memberships you can access"), _DEPARTURES)
            return
        except Exception:
            if not protected.is_deleted:
                ui.label(L("未能讀取隊籍；請重新載入此頁。", "Memberships could not be loaded. Reload this page to retry.")).props("role=alert")
            return
        if protected.is_deleted:
            return
        if identity and not initial["items"]:
            ui.label(L("未能查閱指定隊籍。可搜尋目前有權查看的隊籍。", "This membership is unavailable. You can search memberships currently in scope.")).props("role=status")
        ui.label(L("由離隊生效當日起，成員不再屬於本隊。人員資料和帳戶會保留，已排的當值和補當值仍須處理。",
            "Membership ends on the date you choose. The profile and account stay in place. Review any duties and return duties."))
        state = {"rows": {item["membershipId"]: item for item in initial["items"]}, "page":1,
            "has_next":initial["hasNext"], "search_term":"", "search_turn":0, "searching":False, "review":None,
            "base":None, "choices":{}, "waivers":{}, "groups":{}, "command":None, "busy":False, "generation":0,
            "review_generation":0}
        def changed(*, impacts=False):
            if not mutation.alive() or mutation.navigation_locked() or state["busy"]:
                return
            state["review_generation"] += 1
            state.update(review=None, command=None)
            if impacts:
                if state["base"] is not None:
                    mutation.note(L("選擇已變更，請重新載入離隊影響。", "Selection changed. Load the departure impacts again."))
                state.update(base=None, choices={}, waivers={}, groups={})
                state["generation"] += 1
                details.clear()
            confirm.set_value(False)
            sync()
        def options():
            labels = {}
            for key, row in state["rows"].items():
                team = (L("導學風紀", "Study Prefects") if row["teamId"] == "study_prefects" else
                        row.get("teamName") or L("隊伍名稱未有紀錄", "Team name unavailable"))
                year = row["yearStart"]
                profile = class_detail(row.get("className"), row.get("form"))
                detail = " · ".join(filter(None, (profile, team, f"{year}–{year+1}")))
                labels[key] = person_label(row["name"], detail, match_code=row.get("matchCode"))
            return labels
        def query_changed():
            if not mutation.alive():
                return
            state["search_turn"] += 1
            state["searching"] = False
            search_feedback.set_text(L("搜尋字詞已更改。按「搜尋」讀取結果。", "Search text changed. Select Search to load results."))
            sync()

        async def search(page=1):
            if not mutation.alive() or mutation.navigation_locked() or state["busy"] or page < 1:
                return
            term = query.value or ""
            state["search_turn"] += 1
            turn = state["search_turn"]
            state["searching"] = True
            search_feedback.set_text(L("正在搜尋隊籍…", "Searching memberships…"))
            sync()

            def current():
                return mutation.alive() and turn == state["search_turn"] and term == (query.value or "")

            try:
                data = await run.io_bound(lambda: service.page(query=term, page=page))
                if not current():
                    return
                if state["busy"] or mutation.navigation_locked():
                    search_feedback.set_text("")
                    return
                mutation.projection_loaded()
                keep = {key: value for key, value in state["rows"].items() if key == person.value}
                state["rows"] = {**keep, **{item["membershipId"]: item for item in data["items"]}}
                state.update(page=data["page"], has_next=data["hasNext"], search_term=term)
                pager.set_visibility(data["page"] > 1 or data["hasNext"])
                person.set_options(options())
                if keep.get(person.value) != state["rows"].get(person.value):
                    selection()
                if data["items"]:
                    search_feedback.set_text(L(f"第 {data['page']} 頁", f"Page {data['page']}") if page > 1 or data["hasNext"] else "")
                elif page > 1:
                    search_feedback.set_text(L("此頁已沒有隊籍，可返回上一頁。", "No memberships remain on this page. Go back a page."))
                else:
                    search_feedback.set_text(L("沒有符合條件的隊籍。", "No memberships match this search."))
            except PermissionError:
                mutation.deny()
            except Exception:
                if current():
                    search_feedback.set_text(L("未能搜尋隊籍；原選擇及輸入保留，可重試。",
                        "Could not search memberships. Selection and input are retained; you can retry."))
            finally:
                if current():
                    state["searching"] = False
                    sync()
        def selection():
            if not mutation.alive() or mutation.navigation_locked():
                return
            changed(impacts=True)
            selected = state["rows"].get(person.value)
            if selected and selected["departureId"]:
                end.set_value(selected["endsBefore"])
                mode.set_options({"followup": L("處理已結束隊籍的剩餘影響", "Handle remaining impacts of committed departure")}, value="followup")
            else:
                mode.set_options({"later": L("先結束隊籍，稍後處理影響", "End membership; handle impacts later"),
                    "atomic": L("結束隊籍並一併處理所選影響", "End membership with selected adjustments")})
                mode.set_value(None)
            sync()
        with ui.row().classes("sy-person-search w-full items-center gap-3"):
            query = ui.input(L("搜尋人員", "Search people")).classes("w-full").props("data-testid=departure-search data-sy-browse-only")
            ui.button(L("搜尋", "Search"), on_click=lambda: search()).props("outline data-testid=departure-search-button")
            attach_suggestions(query, lambda term: [row["name"] for row in service.page(query=term)["items"]],
                submit=search, active=lambda: mutation.alive() and not state["busy"] and not mutation.navigation_locked())
        search_feedback = ui.label().props("role=status aria-live=polite data-testid=departure-search-status")
        query.on_value_change(lambda _: query_changed())
        person = ReferenceSearchSelect(options(), label=L("選擇隊籍", "Choose a membership"),
            reference=lambda key: f"{key} {state['rows'][key]['personId']}",
            on_change=lambda _: selection()).classes("w-full").props("data-testid=departure-person data-sy-browse-only")
        with ui.row() as pager:
            previous = ui.button(L("上一頁", "Previous"), on_click=lambda: search(state["page"]-1)).props("flat")
            following = ui.button(L("下一頁", "Next"), on_click=lambda: search(state["page"]+1)).props("flat")
        pager.set_visibility(initial["hasNext"])
        previous.disable()
        following.set_enabled(initial["hasNext"])
        end = ui.input(L("離隊生效日期", "Membership end date (exclusive)"), on_change=lambda _: changed(impacts=True)).props("type=date data-testid=departure-end").classes("w-full")
        mode = ui.radio({"later":L("先結束隊籍，稍後處理影響", "End membership; handle impacts later"),
            "atomic":L("結束隊籍並一併處理所選影響", "End membership with selected adjustments")}, on_change=lambda _: changed(impacts=True)).props("data-testid=departure-mode")
        reason = ui.textarea(L("原因（選填）", "Reason (optional)"), on_change=lambda _: changed()).props("autogrow rows=2 maxlength=2000 data-testid=departure-reason").classes("w-full")
        details = ui.column().classes("w-full gap-2")
        status = ui.label().style("overflow-wrap:anywhere;white-space:pre-line").props("role=status aria-live=polite tabindex=-1 data-testid=departure-status")
        followup = ui.row()

        def terminal():
            state["generation"] += 1
            state["search_turn"] += 1

        def latest_receipt(selected):
            last = mutation.settled_receipt
            if (last and selected and last["departureId"] == selected["departureId"]
                    and last["caseVersion"] == selected["departureVersion"]):
                return last

        def resolved(receipt):
            return bool(receipt and not (receipt["unresolvedAssignmentCount"] or receipt["unresolvedObligationCount"]))

        def sync():
            if not mutation.alive():
                return
            locked = state["busy"] or mutation.navigation_locked()
            for control in (query, person, mode, reason):
                if not control.is_deleted:
                    control.set_enabled(not locked)
            selected = state["rows"].get(person.value)
            end.set_enabled(bool(not locked and (not selected or not selected["departureId"])))
            inspect_button.set_enabled(bool(not locked and selected and end.value and mode.value))
            follow = mode.value == "followup"
            complete = follow and (resolved(latest_receipt(selected)) if state["base"] is None
                                   else not (state["groups"] or state["waivers"]))
            chosen = any(box.value for box in state["groups"].values()) or any(box.value for _, box in state["waivers"].values())
            for control in (mode, reason, review_button, confirm, submit):
                control.set_visibility(not complete)
            review_button.set_enabled(not locked and state["base"] is not None and not mutation.blocked()
                                      and (not follow or chosen))
            can_confirm = not locked and not mutation.blocked() and state["review"] is not None
            confirm.set_enabled(can_confirm)
            submit.set_enabled(bool(can_confirm and confirm.value))
            browsing = not locked and not state["searching"] and state["search_term"] == (query.value or "")
            previous.set_enabled(browsing and state["page"] > 1)
            following.set_enabled(browsing and state["has_next"])

        def describe_departure(result):
            message = L("離隊處理已提交；帳戶保留。", "Departure handling committed; account retained.")
            changes = result["publications"]
            if len(changes) == 1:
                version = changes[0]["version"]
                message += "\n" + L(f"更表已更新至 v{version}。", f"Roster updated to v{version}.")
            elif changes:
                message += "\n" + L(f"已更新 {len(changes)} 份更表。", f"Updated {len(changes)} rosters.")
            message += "\n" + L(f"未處理當值 {result['unresolvedAssignmentCount']} 項，待處理補當值 {result['unresolvedObligationCount']} 項",
                f"Outstanding duties: {result['unresolvedAssignmentCount']}, return obligations: {result['unresolvedObligationCount']}")
            return message

        mutation = AccountMutation(protected, status, test_id="departure", concise=True,
            describe=describe_departure,
            describe_details=lambda result: (
                backup_label(result, L("備份已核對", "Backup verified"), L("備份待修復", "Backup repair pending")) + "\n"
                + L("離隊個案版本：", "Departure case version: ") + str(result["caseVersion"]) + "\n"
                + L("離隊個案參考編號：", "Departure reference: ") + result["departureId"] + "\n"
                + L("操作參考編號：", "Command reference: ") + result["commandId"] + "\n"
                + L("隊籍參考編號：", "Membership reference: ") + result["membershipId"]),
            validator=departure_receipt_matches, on_terminal=terminal, on_idle=sync, retry_backup=True)

        confirm = ui.checkbox(L("我已核對受影響的當值及處理方式", "I reviewed the affected duties and how to handle them")).props("data-testid=departure-confirm")
        def arguments():
            row = state["rows"].get(person.value)
            if not row or not end.value or not mode.value:
                raise ValueError("Select membership, end date and how to handle the change.")
            values = dict(expected_version=row["version"], ends_before=end.value, authority=row["departureAuthority"])
            if row["departureId"]:
                values.update(departure_id=row["departureId"], case_version=row["departureVersion"])
            return values

        def duty_label(item):
            key = seat(item["seat"])
            return f"{date_range_text(key.duty_date, key.duty_date)} · {business_label(key.business, item.get('postLabel'), item.get('postLabelZh'))} · " + L(f"第 {key.seat_index} 席", f"Seat {key.seat_index}")

        async def inspect():
            if not mutation.alive() or mutation.navigation_locked() or state["busy"]:
                return
            if not person.value or not end.value or not mode.value:
                mutation.note(L("請選擇隊籍、離隊生效日期及處理方式。", "Choose a membership, an end date and how to handle the change."))
                return
            changed(impacts=True)
            generation = state["generation"]
            selected_person, selected_mode = person.value, mode.value
            try:
                args = arguments()
                data = await run.io_bound(lambda: service.preview(selected_person, **args))
                if not mutation.alive() or generation != state["generation"]:
                    return
                mutation.projection_loaded()
                state.update(base=data, choices={}, groups={}, waivers={})
                details.clear()
                with details:
                    duties, obligations = len(data["affected"]), len(data["obligations"])
                    if selected_mode != "followup" or duties or obligations:
                        ui.label(L(f"受影響的當值 {duties} 項，補當值安排 {obligations} 項",
                                   f"Affected duties · {duties} · Return duties · {obligations}")).classes("font-medium")
                    selected = state["rows"][selected_person]
                    last = latest_receipt(selected)
                    if not last:
                        reference_details((L("隊籍參考編號", "Membership reference"), selected["membershipId"]),
                                          (L("人員參考編號", "Person reference"), selected["personId"]))
                    if data["pendingRequests"]:
                        ui.label(L("待處理調更須重新核對：", "Pending changes to review: ") + str(len(data["pendingRequests"])))
                    if selected_mode == "later":
                        ui.label(L("離隊後仍須處理餘下的當值及補當值。即使之後未能更改安排，離隊仍會生效。",
                            "Outstanding duties and return duties still need attention. Membership ends even if a later change fails."))
                        for item in data["affected"]:
                            ui.label(f"{duty_label(item)} · v{item['version']}")
                    else:
                        grouped = {}
                        for item in data["affected"]:
                            grouped.setdefault(item["scheduleId"], []).append(item)
                        requested_rosters = set()
                        for roster, items in grouped.items():
                            dates = [item["seat"]["date"] for item in items]
                            with ui.expansion(f"{date_range_text(min(dates), max(dates))} · {len(items)} "+L("項安排", "duties")).classes("w-full").props("data-testid=departure-roster") as expansion:
                                include = ui.checkbox(L("本次處理此表的全部受影響崗位", "Resolve all affected seats in this roster now"), on_change=lambda _: changed())
                                state["groups"][roster] = include
                                body = ui.column().classes("w-full")
                            async def load(event, roster=roster, items=items, body=body):
                                if (not event.value or roster in requested_rosters or generation != state["generation"]
                                        or not mutation.alive() or mutation.navigation_locked()):
                                    return
                                requested_rosters.add(roster)
                                try:
                                    candidates = await run.io_bound(lambda: service.candidates(selected_person, roster,
                                        expected_version=args["expected_version"], publication_version=items[0]["version"], authority=args["authority"]))
                                    if not mutation.alive() or generation != state["generation"] or mutation.navigation_locked():
                                        requested_rosters.discard(roster)
                                        return
                                    with body:
                                        for item in items:
                                            key = seat(item["seat"]).value
                                            opts = person_options((entry["id"], entry["name"], class_detail(entry["className"]))
                                                                  for entry in candidates[key])
                                            opts["__vacant__"] = L("明確留空", "Explicit vacancy")
                                            field = ReferenceSearchSelect(opts, label=duty_label(item), on_change=lambda _: changed()).classes("w-full")
                                            state["choices"][roster, key] = (item, field)
                                except PermissionError:
                                    mutation.deny()
                                except Exception:
                                    requested_rosters.discard(roster)
                                    if mutation.alive() and generation == state["generation"]:
                                        mutation.note(L("替補載入失敗，請重新核對。", "Candidates could not load; review again."))
                            expansion.on_value_change(load)
                    if data["obligations"]:
                        ui.label(L("未完成的補當值", "Outstanding return-cover obligations")).classes("font-semibold")
                        for number, obligation in enumerate(data["obligations"], 1):
                            identity = obligation["id"]
                            with ui.column().classes("w-full gap-1 py-2"):
                                title = L(f"補當值安排 {number}", f"Return obligation {number}")
                                ui.label(f"{title} · {obligation_status(obligation['status'])} · v{obligation['version']}")
                                reference_details((L("補當值參考編號", "Obligation reference"), identity))
                                if args["authority"] == "team_head" or initial["studyScopeSelected"]:
                                    guarded_navigation_link(ui.link(L("核對補當值詳情及可用安排", "Review obligation details and available arrangements"),
                                        f"/members/head/reciprocal/{identity}").classes("min-h-11"))
                                if selected_mode != "later":
                                    checkbox = ui.checkbox(L("行政豁免這項補當值（不代表已履行或對方同意）",
                                        "Waive this return duty. A waiver does not mean it was fulfilled or agreed by the other person."),
                                        on_change=lambda _: changed()).classes("w-full")
                                    state["waivers"][identity] = (obligation, checkbox)
                        if args["authority"] == "system_administrator" and not initial["studyScopeSelected"]:
                            guarded_navigation_link(ui.link(L("選擇學年和隊伍，核對補當值安排", "Select the current team work scope to review return arrangements"),
                                "/members/security/manage?task=study").classes("min-h-11"))
                if selected_mode == "followup" and not (duties or obligations):
                    mutation.note(L("已重新核對。", "Checked again.") if resolved(last)
                        else L("沒有待處理的當值或補當值。", "No duties or return duties remain."))
                elif selected_mode == "followup":
                    mutation.note(L("影響已載入。請選擇這次處理的更表或補當值。", "Impacts loaded. Choose a roster or return duty to review."))
                else:
                    mutation.note(L("影響已載入。選定處理方式後再核對提交內容。", "Impacts loaded. Review the final submission after choosing dispositions."))
                sync()
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and generation == state["generation"]:
                    mutation.note(L("請核對離隊生效日期，然後重新載入隊籍。最後一位 Head 離隊前，請先完成交接。",
                        "Check the end date and reload the membership. Complete the handover before the last Head leaves."))
        async def review():
            if not mutation.alive() or mutation.navigation_locked() or state["busy"] or state["base"] is None:
                return
            changed()
            review_generation = state["review_generation"]
            selected_person, selected_mode, selected_reason = person.value, mode.value, reason.value or ""
            base = state["base"]
            try:
                args, adjustments, waivers = arguments(), [], []
                if selected_mode != "later":
                    for roster, include in state["groups"].items():
                        if not include.value:
                            continue
                        chosen = [(item, field) for (identity, _), (item, field) in state["choices"].items() if identity == roster]
                        expected = sum(item["scheduleId"] == roster for item in base["affected"])
                        if len(chosen) != expected:
                            mutation.note(L("請先展開已勾選的更表，待所有崗位載入後再核對。",
                                            "Open the selected roster and wait for all duties to load before reviewing."))
                            return
                        for item, field in chosen:
                            if field.value is None:
                                mutation.note(duty_label(item) + L("尚未選擇。請選擇接任人或「明確留空」。",
                                    " needs a choice. Select a replacement or Explicit vacancy."))
                                field.run_method("focus")
                                return
                        adjustments.extend({
                        "scheduleId": item["scheduleId"], "version": item["version"], "seat": item["seat"],
                        "personId": None if field.value == "__vacant__" else field.value,
                    } for item, field in chosen)
                    waivers = [{"id":item["id"], "version":item["version"]} for item, field in state["waivers"].values() if field.value]
                if selected_mode == "followup" and not (adjustments or waivers):
                    return
                args.update(adjustments=adjustments, waivers=waivers)
                captured_args = deepcopy(args)
                data = await run.io_bound(lambda: service.preview(selected_person, **captured_args))
                if not mutation.alive() or review_generation != state["review_generation"]:
                    return
                if any(data[key] != base[key] for key in ("affected", "obligations", "pendingRequests", "actorEvidence")):
                    changed(impacts=True)
                    mutation.note(L("離隊影響已更新。請重新載入後再核對。", "Departure impacts have changed. Reload them before confirming."))
                    return
                state.update(review=(data, captured_args, selected_reason, selected_mode, selected_person), command="departure:"+uuid4().hex)
                confirm.set_value(False)
                consequence = {
                    "later": L("將結束隊籍。請跟進受影響的當值及補當值安排。", "Ends the membership. Duty and return-duty impacts remain open."),
                    "atomic": L("將結束隊籍，並處理以下選項。", "Ends the membership and applies the reviewed choices."),
                    "followup": L("將處理已結束隊籍的以下選項。", "Applies the reviewed choices for the ended membership."),
                }[selected_mode]
                summary = L(f"調整 {len(adjustments)} 席當值，豁免 {len(waivers)} 項補當值安排。",
                    f"Duty seats to adjust: {len(adjustments)}. Return-duty obligations to waive: {len(waivers)}.")
                message = L("提交內容已核對，尚未儲存。", "Submission reviewed; not saved.")
                mutation.note(f"{message} {consequence}" if selected_mode == "later" else f"{message} {consequence} {summary}")
            except PermissionError:
                mutation.deny()
            except Exception:
                if not mutation.alive() or review_generation != state["review_generation"]:
                    return
                state["review"] = None
                mutation.note(L("選擇不完整或資料已變更。每個處理中的崗位需明確選擇。", "Choices are incomplete or source changed. Explicitly resolve each selected seat."))
            ready()
        def ready():
            sync()
        async def apply():
            if not mutation.alive() or state["busy"] or mutation.blocked() or state["review"] is None or not confirm.value:
                return
            data, args, note, action, identity = deepcopy(state["review"])
            command, generation = state["command"], state["generation"]
            method = {"later":service.end_membership, "atomic":service.end_with_adjustments, "followup":service.resolve_impacts}[action]
            state["busy"] = True
            sync()
            async def presented(result):
                if not mutation.alive() or generation != state["generation"]:
                    return
                followup.clear()
                if result["backupStatus"] != "pending":
                    state.update(base=None, choices={}, waivers={}, groups={}, review=None, command=None)
                    state["generation"] += 1
                    details.clear()
                    confirm.set_value(False)
                    state["rows"][identity].update(version=result["membershipVersion"], departureId=result["departureId"],
                        departureVersion=result["caseVersion"], endsBefore=result["endsBefore"])
                    mode.set_options({"followup": L("處理已結束隊籍的剩餘影響", "Handle remaining impacts of committed departure")}, value="followup")
                    reason.set_value("")
                    # A confirmed departure owns this page. The matching generation was
                    # checked above and the form stays locked until this callback ends.
                    ui.run_javascript("document.body.dataset.syFormDirty = 'false'")
                    href = _DEPARTURES + "?" + urlencode({"identity": result["membershipId"]})
                    if result["unresolvedAssignmentCount"] or result["unresolvedObligationCount"]:
                        with followup:
                            guarded_navigation_link(ui.link(
                                L("處理原隊籍的剩餘影響", "Handle remaining impacts for this membership"), href
                            )).classes("min-h-11").props("data-testid=departure-followup")
                await ui.run_javascript("document.querySelector('[data-testid=departure-status]')?.focus()")
            try:
                await mutation.submit(method, (identity,), dict(**args, fingerprint=data["fingerprint"],
                    reason=note, confirmed=True, command_id=command),
                    expected={"kind":"departure", "review":data, "action":action}, after=presented, result_path=None)
            finally:
                state["busy"] = False
                sync()
        inspect_button = ui.button(L("載入離隊影響", "Load departure impacts"), on_click=inspect).props("outline data-testid=departure-inspect")
        inspect_button.disable()
        details.move(ui.context.slot.parent)
        review_button = ui.button(L("核對提交內容", "Review submission"), on_click=review).props("outline data-testid=departure-review")
        mutation.move_feedback(ui.context.slot.parent)
        followup.move(ui.context.slot.parent)
        confirm.move(ui.context.slot.parent)
        submit = ui.button(L("確認所選處理", "Confirm selected handling"), on_click=apply).props("data-testid=departure-submit")
        submit.disable()
        confirm.on_value_change(lambda _: ready())
        if identity and initial["items"]:
            person.set_value(initial["items"][0]["membershipId"])
        sync()
