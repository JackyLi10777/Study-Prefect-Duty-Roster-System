"""Identity review for current Heads."""
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.backup_presentation import backup_label
from uuid import uuid4
from copy import deepcopy
from nicegui_app.ui.account_mutation import AccountMutation
from nicegui_app.ui.reviewed_mutation_receipts import correction_receipt_matches
from nicegui import ui, run
from nicegui_app.ui.workflow_navigation import ChoicePager
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.person_labels import person_options


def blocker_label(code):
    return {
        "coordinate_scheduling_correction": L("更正會影響已發布的當值。請展開「同時調整已發布當值」，選擇替補或留空後重新核對；也可先另行調整安排或處理例外。", "This correction affects published duties. Expand Also adjust published duties and select replacements or vacancies, then review again. You can also adjust the duties or resolve exceptions separately."),
        "choose_attribution": L("請為每項紀錄選擇歸屬，再核對。", "Choose a disposition for every listed resource, then review."),
        "merge_link_cycle": L("合併連結會形成循環；請分離或重新指定相關連結。", "These merge links would form a cycle. Detach or repoint the affected links."),
        "merged_membership_must_be_inactive": L("仍被合併的身份不能同時啟用隊籍；請明確解除連結或保留停用。", "A merged identity cannot have an active membership. Explicitly detach its link or keep the membership inactive."),
        "mapping_requires_unmerged_person": L("匯入對應須指向未被合併的明確身份，不能用舊連結猜測。", "Choose an unmerged person for each import mapping; old links are not identity guesses."),
        "matching_fairness_memberships_required": L("雙方須有同一隊伍、同一學年的隊籍；請核對學年，不會跨隊或跨年合計。", "Both people need memberships in the selected team and school year; no cross-team or cross-year totals are combined."),
        "manual_baseline_amount_exceeded": L("轉移數量超過來源的手動基準；已發布當值不能當作手動基準轉移。", "The selected amount exceeds the source manual baseline. Published duties cannot be transferred as a manual baseline."),
        "manual_baseline_balance_invalid": L("基準結餘不一致；請先核對公平資料，未作更改。", "Baseline balances are inconsistent. Review fairness data first; nothing changed."),
        "leave_attribution_conflict": L("目標身份在同日已有請假紀錄；請先明確處理該紀錄，不會覆寫或合併歷史。", "The target already has a leave record on that date. Resolve it explicitly; history will not be overwritten or merged."),
        "obligation_ownership_review_required": L("請核對雙方的身分。兩人須為不同的成員，首次代崗的成員須與獲接替的一方相符。已結束的紀錄會保留，系統不會自動豁免。", "Review obligation ownership: parties must be distinct, closed obligations stay historical, and the first cover duty must match the current entitled person. No automatic waiver."),
        "assignment_constraints": L("安排不符合目前資格、可當值日期或崗位限制；請更改歸屬。", "The proposed assignments fail current eligibility, availability or seat constraints; revise attribution."),
        "assist_weekday_already_owned": L("另一份隊籍已負責這個 Assist. in charge 固定星期；請保留停用，或先明確處理現有負責人。", "Another membership owns this fixed Assist. in charge weekday. Keep this membership inactive or explicitly resolve its current owner first."),
        "use_independent_administrator": L("你不能在這次更正中停用自己的帳戶。如需停用，請另一位現任 Head 處理。", "Another current Head must suspend your account."),
        "resolve_linked_merge_first": L("請先分離已連結的合併，再重新核對。", "Separate the linked merge first, then review again."),
        "choose_membership_disposition": L("請確認保留目標身份的隊籍設定。", "Confirm keeping the target membership profile."),
        "account_disposition_executor_not_implemented": L("已有帳戶／信箱：請改用「核對並合併身份」並逐項選擇帳戶處理方式。", "Existing account/mailbox: use reviewed identity merge and choose each account disposition explicitly."),
        "business_attribution_executor_not_implemented": L("已有當值或申請紀錄：請改用逐項歸屬核對，不能直接合併。", "Existing duties/business records require per-record attribution review, not the direct merge shortcut."),
        "fairness_attribution_executor_not_implemented": L("已有公平統計：須先完成歸屬處理。", "Existing fairness totals require attribution support."),
        "target_membership_required": L("目標身份需要有效隊籍。", "The target needs an active membership."),
        "merge_chain_disposition_not_implemented": L("連鎖合併尚未支援。", "Chained merge disposition is not implemented."),
        "post_merge_attribution_required": L("合併後已有新資料；請使用核對分離，逐項選擇歸屬，不會盲目還原。", "Post-merge data needs reviewed separation with explicit per-record attribution; no blind rollback."),
        "source_already_merged": L("來源身份已合併，請先處理分離更正。", "Source is already merged; review separation first."),
        "target_already_merged": L("目標身份已合併，請選擇目前身份。", "Target is already merged; select the current identity."),
    }.get(code, code)


def _name_comparison(current, before, proposed):
    previous = before["name_en"] or ""
    replacement = (proposed["nameEn"] or "").strip()
    if previous and not replacement:
        replacement = L("將移除英文姓名", "English name will be removed")
    with ui.element("dl").classes("sy-identity-names"):
        for label, name, english in (
            (L("更正前", "Before"), current, previous),
            (L("更正後", "After"), proposed["nameZh"].strip(), replacement),
        ):
            with ui.element("div"):
                with ui.element("dt"):
                    ui.label(label)
                with ui.element("dd"):
                    ui.label(name).classes("font-semibold")
                    if english:
                        ui.label(english)


def _related_records(before):
    ui.label(L("相關紀錄", "Related records")).classes("font-semibold")
    with ui.element("dl").classes("sy-identity-totals"):
        for key, label in (
            ("memberships", L("隊籍", "Memberships")), ("mappings", L("來源對應", "Source mappings")),
            ("dated_draft_revisions", L("草稿版本", "Draft revisions")),
            ("publication_revisions", L("已發布版本", "Published revisions")),
            ("requests", L("申請", "Requests")), ("obligations", L("補當值", "Return duties")),
            ("logins", L("登入身份", "Login identities")),
        ):
            with ui.element("div"):
                with ui.element("dt"):
                    ui.label(label)
                with ui.element("dd"):
                    ui.label(str(len(before[key])))


@ui.page("/members/security/identities")
async def identity_correction_page():
    with surface(L("身份核對與更正", "Identity review and correction")) as protected:
        ui.label(L("身份核對與更正", "Identity review and correction")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        if not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L("系統管理", "System administration"), "/members/security/manage").classes("min-h-11")
        ui.link(L("全域管理操作說明", "Global administration guide"), "/members/help#system-admin")
        try:
            service = get_member_portal().identity_correction()
            first_page = await run.io_bound(service.people, with_page=True)
            initial = first_page["items"]
        except Exception:
            if protected.is_deleted:
                return
            ui.label(L("只有現任 Head 可更正身份資料。", "Only a current Head can correct identity records.")).props("role=alert data-testid=correction-denied")
            return
        if protected.is_deleted:
            return
        ui.label(L("身份更正保留歷史更表及同意紀錄，不會自動合併帳戶或權限。",
            "Identity corrections retain historical rosters and consent records. Accounts and permissions are not combined automatically."))
        state = {"people": {person["id"]: person for person in initial}, "review": None, "command": None,
                 "generation": 0, "searchGeneration": 0, "busy": False, "choices": {}, "attribution_controls": []}
        def people_labels(extra=()):
            names = {key: row['name'] for key, row in state['people'].items()}
            names.update({side['person']['id']: side['person']['name_zh'] for side in extra if side})
            def detail(identity):
                row = state["people"].get(identity, {})
                if not row.get("namesake"):
                    return ""
                return " · ".join(filter(None, (row["className"], row["nameEn"])))
            return person_options((identity, name, detail(identity)) for identity, name in names.items())
        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=correction-status").style("overflow-wrap:anywhere")

        def terminal():
            state["generation"] += 1

        def page_controls():
            return (query, search_button, person, target, action, name_zh, name_en, namespace, source_key, disposition, fairness_year, fairness_weight, fairness_duties, reason, confirm, preview_button, submit, *pager.buttons, discover, load_scheduling, *state["attribution_controls"], *(state["scheduling_editor"].controls if state.get("scheduling_editor") else ()),)

        def sync():
            if not mutation.alive():
                return
            locked = state["busy"] or mutation.navigation_locked()
            for control in page_controls():
                if not control.is_deleted:
                    control.set_enabled(not locked)
            pager.set_enabled(not locked)
            submit.set_enabled(bool(not locked and not mutation.blocked() and state["review"] and not state["review"]["blockers"] and confirm.value))

        mutation = AccountMutation(protected, status, test_id="correction", concise=True, retry_backup=True,
            describe=lambda result: L("更正已生效，通知已記錄。", "Correction applied; notification recorded.")+f" v{result['version']}"
                + ("" if result["backupStatus"] == "pending" else " · "+backup_label(result,L("備份已核對","Backup verified"),"")),
            validator=correction_receipt_matches, on_terminal=terminal, on_idle=sync)


        def invalidate_review():
            if not mutation.alive() or mutation.busy or mutation.unresolved():
                return
            if mutation.settled_receipt and not mutation.blocked():
                mutation.settled_receipt = None
                mutation.note("")
            elif state["review"]:
                mutation.note("")
            state.update(review=None, command=None)
            state["generation"] += 1
            confirm.set_value(False)
            submit.disable()
            evidence.clear()

        def changed():
            if not mutation.alive() or mutation.busy or mutation.unresolved():
                return
            invalidate_review()
            state["choices"], state["attribution_controls"] = {}, []
            attribution_panel.clear()
            state["scheduling_editor"] = None
            scheduling_panel.clear()
            load_scheduling.set_visibility(action.value == "correct_scheduling_inputs")
            discover.set_visibility(action.value in {"merge_reviewed", "separate_reviewed"})
            target.set_visibility(action.value in {"move_source_mapping", "merge_unallocated", "merge_reviewed", "attribute_manual_fairness", "correct_scheduling_inputs"})
            fairness_panel.set_visibility(action.value == "attribute_manual_fairness")
            name_zh.set_visibility(action.value == "correct_name")
            name_en.set_visibility(action.value == "correct_name")
            namespace.set_visibility(action.value == "move_source_mapping")
            source_key.set_visibility(action.value == "move_source_mapping")
            disposition.set_visibility(action.value == "merge_unallocated")

        def select_source():
            if not mutation.alive() or mutation.busy or mutation.unresolved():
                return
            current = state["people"].get(person.value, {})
            name_zh.set_value(current.get("name", ""))
            name_en.set_value(current.get("nameEn") or "")
            changed()

        async def discover_scheduling():
            if not mutation.alive() or mutation.busy or mutation.unresolved() or state["busy"] or person.value not in state["people"] or target.value not in state["people"]:
                return
            state["busy"] = True
            generation = state["generation"]
            try:
                result = await run.io_bound(lambda: service.scheduling_inventory(person.value,target.value))
                if not mutation.alive() or generation != state["generation"]:
                    return
                state["people"][person.value]["version"] = result["sourceVersion"]
                scheduling_panel.clear()
                from nicegui_app.ui.identity_scheduling import SchedulingEditor
                with scheduling_panel:
                    state["scheduling_editor"] = SchedulingEditor(result["memberships"],
                        {key:people_labels()[key] for key in (person.value,target.value)}, invalidate_review,result["assignments"])
                    state['scheduling_assignments'] = result['assignments']
                mutation.note(L("已載入目前設定；請明確選擇要更正的資料，尚未儲存。", "Current settings loaded. Explicitly select the correction; nothing saved."))
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("未能載入設定；請核對兩個身份再試。", "Could not load settings; check both people and retry."))
            finally:
                state["busy"] = False

        async def discover_attribution():
            if not mutation.alive() or mutation.busy or mutation.unresolved() or state["busy"] or person.value not in state["people"]:
                return
            state["busy"] = True
            generation = state["generation"]
            try:
                result = await run.io_bound(lambda: service.attribution_inventory(person.value, action.value,
                    expected_version=state["people"][person.value]["version"],
                    target_id=target.value if action.value == "merge_reviewed" else None))
                if not mutation.alive() or generation != state["generation"]:
                    return
                from nicegui_app.ui.identity_attribution import render_attributions
                state["choices"] = {}
                attribution_panel.clear()
                with attribution_panel:
                    sides = (result["before"], result["target"], *result.get("relatedPeople",[]))
                    labels = people_labels(sides)
                    people = {side['person']['id']: labels[side['person']['id']] for side in sides if side}
                    state["attribution_controls"] = render_attributions(result["resources"], people, state["choices"], invalidate_review)
                mutation.note(L("已載入目前紀錄。請選擇歸屬後核對，尚未儲存。", "Current records loaded. Choose dispositions and review; nothing is saved."))
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("未能載入，請重新搜尋身份再試。", "Could not load records; search the identities and retry."))
            finally:
                state["busy"] = False

        async def search(page=1):
            if not mutation.alive() or state["busy"] or mutation.busy or mutation.unresolved():
                return
            state["searchGeneration"] += 1
            generation, term = state["searchGeneration"], query.value or ""
            try:
                window = await run.io_bound(lambda: service.people(query=term, page=page, with_page=True))
                if (not mutation.alive() or generation != state["searchGeneration"] or (query.value or "") != term
                        or state["busy"] or mutation.busy or mutation.unresolved()):
                    return
                rows = window["items"]
                mutation.projection_loaded()
                selected = {key: value for key, value in state["people"].items() if key in {person.value, target.value}}
                state["people"] = {**selected, **{row["id"]: row for row in rows}}
                previous_row = selected.get(person.value)
                if previous_row and any(state["people"][key] != row for key, row in selected.items()):
                    current = state["people"][person.value]
                    if name_zh.value == previous_row["name"]:
                        name_zh.set_value(current["name"])
                    if (name_en.value or "") == (previous_row["nameEn"] or ""):
                        name_en.set_value(current["nameEn"] or "")
                    invalidate_review()
                    mutation.note(L("此人的資料已更新，請重新核對。", "This record changed. Review the latest details."))
                options = people_labels()
                person.set_options(options)
                target.set_options(options)
                pager.show(page, window["hasNext"])
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and generation == state["searchGeneration"]:
                    mutation.note(L("未能搜尋，輸入已保留。", "Search failed; input is retained."))

        def values():
            if not mutation.alive() or mutation.busy or mutation.unresolved():
                return
            if action.value == "correct_scheduling_inputs":
                if not state.get("scheduling_editor"):
                    raise ValueError("Load current scheduling settings first.")
                return state["scheduling_editor"].values(target.value)
            if action.value == "attribute_manual_fairness":
                def integer(value):
                    return int(value) if type(value) is float and value.is_integer() else value
                return {"targetId": target.value, "teamId": "study_prefects", "yearStart": integer(fairness_year.value),
                    "weight": fairness_weight.value, "duties": integer(fairness_duties.value)}
            if action.value in {"merge_reviewed", "separate_reviewed"}:
                return {"targetId": target.value if action.value == "merge_reviewed" else None, "dispositions": dict(state["choices"])}
            if action.value == "correct_name":
                return {"nameZh": name_zh.value, "nameEn": name_en.value or None}
            if action.value == "move_source_mapping":
                return {"targetId": target.value, "namespace": namespace.value, "sourceKey": source_key.value}
            if action.value == "merge_unallocated":
                return {"targetId": target.value, "membershipDisposition": "KEEP_TARGET_PROFILE" if disposition.value else None}
            return {}

        async def preview():
            if not mutation.alive() or mutation.busy or mutation.unresolved() or state["busy"] or person.value not in state["people"] or not action.value:
                return
            generation = state["generation"]
            state["busy"] = True
            try:
                chosen_id, chosen_action, selected_values = person.value, action.value, values()
                version = state["people"][chosen_id]["version"]
                result = await run.io_bound(lambda: service.preview(chosen_id, chosen_action, expected_version=version, values=selected_values))
                if not mutation.alive() or generation != state["generation"]:
                    return
                state.update(review=result, command="identity-correction:"+uuid4().hex)
                mutation.note(L("核對完成，尚未儲存。", "Review complete; not saved."))
                evidence.clear()
                with evidence:
                    for code in result["blockers"]:
                        ui.label(blocker_label(code)).props("role=alert")
                    if result.get("constraintDetail"):
                        ui.label(result["constraintDetail"]).props("role=alert").style("overflow-wrap:anywhere")
                    before = result["before"]
                    names = people_labels((before, result['target'], *result.get('relatedPeople', [])))
                    current = f"{names[chosen_id]} · v{version}"
                    if chosen_action == "correct_name":
                        _name_comparison(current, before["person"], result["values"])
                    else:
                        ui.label(current).style("overflow-wrap:anywhere")
                    if result["target"]:
                        ui.label(L("目標：", "Target: ")+names[result['target']['person']['id']]).style("overflow-wrap:anywhere")
                    if result.get("manualFairness"):
                        ui.label(L("只轉移指定手動基準：發布當值、分鐘、歷史帳本及帳戶權限不變。", "Only the specified manual baseline moves: published duties, minutes, historical ledger and account authority are unchanged."))
                        for effect in result["manualFairness"]["effects"]:
                            old, new = effect["before"], effect["after"]
                            ui.label(f"{names.get(effect['personId'], L('人員資料未能顯示', 'Person details unavailable'))} · "+L("點數", "Points")+
                                f" {old['history_weight_anchor']:g} → {new['history_weight_anchor']:g} · "+L("次數", "Duties")+
                                f" {old['history_duties_anchor']} → {new['history_duties_anchor']}").style("overflow-wrap:anywhere")
                    if result.get("schedulingInputs"):
                        from nicegui_app.ui.identity_scheduling import render_impact
                        render_impact(result["schedulingInputs"], names, state.get('scheduling_assignments', ()))
                    _related_records(before)
                    ui.label(L("保留歷史更表。確認紀錄及帳戶權限不會轉移。", "Past rosters are retained. Consent records and account permissions stay with their owners."))
                    for item in result.get("resources", []):
                        chosen = result["values"]["dispositions"].get(item["key"])
                        if chosen:
                            from nicegui_app.ui.identity_attribution import resource_label, choice_label
                            names = {side["person"]["id"]: side["person"]["name_zh"] for side in
                                (result["before"], result["target"], *result.get("relatedPeople",[]))}
                            ui.label(f"{resource_label(item, names)} → {choice_label(chosen, names)}").style("overflow-wrap:anywhere")
                    if result.get("mergeLinks"):
                        ui.label(L("更正後的連結（不是登入或權限轉移）：", "Reviewed resulting links (not login or privilege transfer):"))
                        for source_id, target_id in result["mergeLinks"]["after"]:
                            ui.label(f"{names.get(source_id, L('人員資料未能顯示', 'Person details unavailable'))} → {names.get(target_id, L('人員資料未能顯示', 'Person details unavailable'))}").style("overflow-wrap:anywhere")
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("核對失敗或身份版本已變更；請重新搜尋再核對。", "Review failed or the identity version changed; search again and review."))
            finally:
                state["busy"] = False

        async def apply():
            review = state["review"]
            if not mutation.alive() or state["busy"] or mutation.blocked() or review is None or review["blockers"] or not confirm.value:
                return
            state["searchGeneration"] += 1
            captured = deepcopy(review)
            command, selected_reason = state["command"], reason.value or ""
            generation = state["generation"]
            state["busy"] = True
            sync()
            async def presented(result):
                if not mutation.alive() or generation != state["generation"] or command != state["command"]:
                    return
                rows = await run.io_bound(lambda: service.corrected_people(result["personId"], result["targetId"]))
                if not mutation.alive() or generation != state["generation"] or command != state["command"]:
                    return
                row = rows[result["personId"]]
                if row["version"] < result["version"]:
                    raise ValueError("Identity correction readback regressed")
                state["people"].update(rows)
                options = people_labels()
                person.set_options(options)
                target.set_options(options)
                confirm.set_value(False)
                if captured["action"] == "correct_name":
                    name_zh.set_value(row["name"])
                    name_en.set_value(row["nameEn"] or "")
                await ui.run_javascript("document.querySelector('[data-testid=correction-status]')?.focus()")
                if not mutation.alive() or mutation.pending_backup():
                    return
                state.update(review=None, command=None)
                reason.set_value("")
                evidence.clear()
                mutation.projection_loaded()
                ui.run_javascript("document.body.dataset.syFormDirty = 'false'")
            try:
                await mutation.submit(service.apply, (captured["personId"], captured["action"]),
                    dict(expected_version=captured["before"]["person"]["version"], values=captured["values"],
                        fingerprint=captured["fingerprint"], confirmed=True, command_id=command, reason=selected_reason),
                    expected={"kind":"identity_correction", "review":captured}, after=presented, result_path=None)
            finally:
                state["busy"] = False
                sync()


        with ui.row().classes("sy-person-search w-full items-center gap-3"):
            query = ui.input(L("搜尋姓名", "Search names")).classes("w-full").props("data-sy-browse-only")
            search_button = ui.button(L("搜尋身份", "Search identities"), on_click=lambda: search()).props("outline data-testid=correction-search")
            attach_suggestions(query, lambda term: [row["name"] for row in service.people(query=term)],
                submit=search, active=lambda: mutation.alive() and not state["busy"] and not mutation.navigation_locked())
        pager = ChoicePager(search, first_page["hasNext"])
        options = people_labels()
        person = ui.select(options, with_input=True, label=L("來源身份", "Source person"), on_change=select_source).classes("sy-choice-wrap w-full").props("data-testid=correction-person data-sy-browse-only", remove="hide-selected fill-input")
        action = ui.radio({"correct_name": L("更正姓名", "Correct name"), "move_source_mapping": L("更正來源識別碼歸屬", "Correct source-key ownership"),
            "merge_reviewed": L("核對並合併身份（含帳戶與安排）", "Review and merge identities with accounts and duties"),
            "separate_reviewed": L("更正誤合併並逐項核對歸屬", "Correct a mistaken merge with explicit attribution"),
            "attribute_manual_fairness": L("更正手動公平基準歸屬", "Correct manual fairness baseline attribution"),
            "correct_scheduling_inputs": L("更正雙方資格與可當值設定", "Correct both people's scheduling inputs")}, on_change=changed).props("data-testid=correction-action")
        target = ui.select(options, with_input=True, label=L("目標身份", "Target person"), on_change=changed).classes("sy-choice-wrap w-full").props("data-testid=correction-target", remove="hide-selected fill-input")
        name_zh = ui.input(L("已確認中文姓名", "Confirmed Chinese name"), on_change=invalidate_review).classes("w-full").props("data-testid=correction-name")
        name_en = ui.input(L("英文姓名（選填）", "English name (optional)"), on_change=invalidate_review).classes("w-full")
        namespace = ui.input(L("來源系統", "Source namespace"), on_change=changed).classes("w-full")
        source_key = ui.input(L("來源識別碼", "Source row key"), on_change=changed).classes("w-full")
        disposition = ui.checkbox(L("保留目標隊籍；停用來源隊籍；不轉移帳戶或權限", "Keep target memberships, deactivate source memberships; do not transfer accounts or privileges"), on_change=changed)
        with ui.column().classes("w-full gap-2") as fairness_panel:
            ui.label(L("常規當值 · 導學風紀。選擇學年及要從來源移至目標的手動權重／次數；可分次更正，不必合併身份。這不代表出席或新增服務分鐘。",
                "Regular duties · Study Prefects. Select the school year and manual weight/count to move from source to target. Partial corrections do not require merging identities and do not assert attendance or add service minutes."))
            fairness_year = ui.number(L("學年開始年份", "School-year start"), min=1, max=9998, step=1, on_change=invalidate_review).classes("w-full").props("data-testid=fairness-year")
            fairness_weight = ui.number(L("轉移手動權重", "Manual weight to transfer"), min=0, step=0.25, on_change=invalidate_review).classes("w-full").props("data-testid=fairness-weight")
            fairness_duties = ui.number(L("轉移手動次數", "Manual duty count to transfer"), min=0, step=1, on_change=invalidate_review).classes("w-full").props("data-testid=fairness-duties")
        discover = ui.button(L("載入歸屬核對", "Load attribution review"), on_click=discover_attribution).props("outline data-testid=attribution-load")
        attribution_panel = ui.column().classes("w-full gap-2").props("data-testid=attribution-resources")
        load_scheduling = ui.button(L("載入目前資格與日期設定", "Load current scheduling settings"), on_click=discover_scheduling).props("outline data-testid=scheduling-load")
        scheduling_panel = ui.column().classes("w-full gap-2").props("data-testid=scheduling-editor")
        reason = ui.textarea(L("原因（選填）", "Reason (optional)"), on_change=invalidate_review).classes("w-full").props("autogrow rows=2 maxlength=2000")
        evidence = ui.column().classes("w-full gap-1").props("data-testid=correction-impact")
        preview_button = ui.button(L("核對影響", "Review impact"), on_click=preview).props("outline data-testid=correction-preview")
        confirm = ui.checkbox(L("確認已核對這項身份更正", "I confirm this identity correction"), on_change=sync).props("data-testid=correction-confirm")
        submit = ui.button(L("確認更正", "Confirm correction"), on_click=apply).props("data-testid=correction-submit")
        changed()
