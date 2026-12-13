"""Explicit, version-bound occupancy exceptions, separate from ordinary edits."""
from roster_policy.configurable import parse_business_id
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.backup_presentation import backup_label
from uuid import uuid4
from copy import deepcopy
from nicegui_app.ui.account_mutation import AccountMutation
from nicegui_app.ui.reviewed_mutation_receipts import occupancy_receipt_matches, retirement_receipt_matches
from nicegui import ui, run
from nicegui_app.ui.workflow_navigation import ChoicePager
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import surface, L
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.person_labels import person_options
from roster_policy.configurable import BusinessId


@ui.page("/members/security/occupancy")
async def system_occupancy(request_id: str = "", version: int = 0, disposition: str = "", publication: str = ""):
    retiring = bool(request_id and disposition == "retire")
    selected_publication = publication if publication and not request_id else None
    with surface(L("系統管理員 · 當值衝突例外", "System Administrator · Duty conflict exceptions")) as protected:
        ui.label(L("核對結束申請", "Review request closure") if retiring else
                 L("核對更表行政例外", "Review an administrative roster exception")).classes("text-2xl font-semibold")
        if not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L("系統管理", "System administration"), "/members/security/manage").classes("min-h-11")
        try:
            portal = get_member_portal()
            service = portal.system_occupancy()
            initial = await run.io_bound(lambda: service.page(publication=selected_publication))
        except PermissionError:
            if not protected.is_deleted:
                ui.label(L("只有系統管理員可處理這項例外。", "Only system administrators can handle this exception.")).props("role=alert data-testid=occupancy-denied")
            return
        except Exception:
            if not protected.is_deleted:
                ui.label(L("暫時無法核對當值安排。", "Could not check the duty arrangements.")).props("role=alert")
                ui.button(L("重新載入", "Reload"), on_click=ui.navigate.reload).props("outline")
            return
        if protected.is_deleted:
            return
        request_ref = (request_id, version) if request_id else None
        if request_id.isascii() and len(request_id) == 36 and all(c in "0123456789abcdef-" for c in request_id):
            ui.link(L("返回原申請", "Back to the original request"),
                    f"/members/head/exchanges/{request_id}").classes("min-h-11")
        year = initial["scope"]["yearStart"]
        ui.label(L(f"導學風紀 · {year}–{year + 1} 學年", f"Study Prefects · {year}–{year + 1} school year"))
        if not retiring:
            ui.label(L("確認只適用於列出的例外，不代表衝突已解除或對方已同意。其他當值、人員設定及隊籍維持不變。",
                "Approval covers only the listed exceptions. It does not resolve conflicts or imply consent. Other duties, profiles and memberships stay unchanged."))
        state = {"page": initial, "batch": [], "labels": {}, "people": {}, "review": None, "command": None, "busy": False, "generation": 0}
        display_people = {}
        def person_name(identity):
            if identity is None:
                return L('留空待安排', 'Unassigned')
            known = {cell['personId']: cell['name'] for row in state['page']['publications'] for cell in row['cells'] if cell['personId'] and cell['name']}
            return {**known, **display_people, **state['people']}.get(identity, L('人員資料未能顯示', 'Person details unavailable'))
        def roster_label(identity):
            row = next((item for item in state['page']['publications'] if item['id'] == identity), None)
            if row:
                modes = {'weekly': L('常規更表', 'Regular roster'), 'cp': 'CP Test Revision', 'custom': L('自訂更表', 'Custom roster')}
                return f"{date_range_text(row['start'], row['start'])} · {modes.get(row['mode'], L('更表', 'Roster'))}"
            dates = sorted({item['seat']['date'] for item in state['batch'] if item['scheduleId'] == identity})
            from nicegui_app.ui.date_display import date_selection_text
            return date_selection_text(dates).replace('\n', ' · ') if dates else L('相關更表', 'Related roster')
        def duty_label_for_key(identity, key):
            cell = next((cell for row in state['page']['publications'] if row['id'] == identity for cell in row['cells'] if cell['key'] == key), None)
            if cell:
                return f"{date_range_text(cell['seat']['date'], cell['seat']['date'])} · {business_label(parse_business_id(cell['seat']['post']), cell.get('postLabel') or cell['seat'].get('postLabel'), cell.get('postLabelZh') or cell['seat'].get('postLabelZh'))} · {cell['seat']['seatIndex']}"
            return roster_label(identity) + ' · ' + L('相關當值', 'Related duty')
        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=occupancy-status").style("overflow-wrap:anywhere")

        def terminal():
            state["generation"] += 1

        def page_controls():
            return (publication, slots, search, search_button, person, vacancy, add_button, reason, administrative, review_button, consent, submit, *pager.buttons, reload,)

        def sync():
            if not mutation.alive():
                return
            locked = state["busy"] or mutation.busy or mutation.unresolved()
            for control in page_controls():
                if not control.is_deleted:
                    control.set_enabled(not locked)
            pager.set_enabled(not locked)
            submit.set_enabled(bool(not locked and not mutation.blocked() and state["review"] and not state["review"]["blockers"] and consent.value))
            review_button.set_enabled(not locked and not mutation.blocked() and bool(state["batch"] or request_ref))

        mutation = AccountMutation(protected, status, test_id="occupancy", concise=True,
            describe=lambda result: (L("申請已結束。", "Request closed.") if retiring else L("行政例外已生效。", "Administrative exception applied."))+" · "+backup_label(result,L("備份已核對","Backup verified"),L("備份待修復","Backup repair pending")),
            validator=retirement_receipt_matches if retiring else occupancy_receipt_matches, on_terminal=terminal, on_idle=sync)


        def invalidate():
            if not mutation.alive() or mutation.busy or mutation.unresolved():
                return
            state.update(review=None, command=None)
            state["generation"] += 1
            consent.set_value(False)
            submit.disable()
            impact.clear()

        def publications(data):
            return {row["id"]: f"{roster_label(row['id'])} · v{row['version']}" for row in data["publications"]}

        def choose_publication():
            if not mutation.alive() or mutation.busy or mutation.unresolved():
                return
            clear_suggestions()
            row = next((row for row in state["page"]["publications"] if row["id"] == publication.value), None)
            slots.set_options({cell["key"]: f"{date_range_text(cell['seat']['date'], cell['seat']['date'])} · {business_label(parse_business_id(cell['seat']['post']), cell.get('postLabel') or cell['seat'].get('postLabel'), cell.get('postLabelZh') or cell['seat'].get('postLabelZh'))} · {cell['seat']['seatIndex']} · {cell['name'] or L('空缺', 'Vacant')}"
                for cell in row["cells"]} if row else {}, value=None)

        async def load(page):
            if not mutation.alive() or mutation.busy or mutation.unresolved() or state["busy"]:
                return
            try:
                data = await run.io_bound(lambda: service.page(page=page, publication=selected_publication))
                if not mutation.alive():
                    return
                mutation.projection_loaded()
                state["page"] = data
                options = publications(data)
                publication.set_options(options, value=selected_publication if page == 1 and selected_publication in options else None)
                choose_publication()
                pager.show(page, data["hasNext"])
                # Staged edits retain their reviewed versions; refresh invalidates
                # only the acceptance, never silently rebases them.
                invalidate()
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("未能載入，暫存修改保留。", "Could not load; staged changes retained."))

        def clear_people():
            state["people"] = {}
            state["searchTurn"] = state.get("searchTurn", 0) + 1
            person.set_options({}, value=None)

        def seat_scope():
            roster = next((row for row in state["page"]["publications"] if row["id"] == publication.value), None)
            cell = next((row for row in roster["cells"] if row["key"] == slots.value), None) if roster else None
            if cell:
                return roster["id"], roster["version"], cell["seat"]

        def suggest_people(term, scope):
            if scope is None:
                return []
            return [row["name"] for row in service.people_for_seat(*scope, query=term)]

        async def search_people():
            if not mutation.alive() or state["busy"] or mutation.busy or mutation.unresolved():
                return
            clear_people()
            turn = state["searchTurn"]
            scope = seat_scope()
            if scope is None:
                mutation.note(L("請先選擇更表及當值安排。", "Choose a roster and duty first."))
                return
            term = search.value or ""
            try:
                rows = await run.io_bound(service.people_for_seat, *scope, query=term)
                if not mutation.alive() or state["searchTurn"] != turn or scope != seat_scope():
                    return
                state["people"] = {row["id"]: row["name"] for row in rows}
                display_people.update(state['people'])
                person.set_options(person_options((row['id'], row['name'], '') for row in rows), value=None)
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("未能搜尋，請重試。", "Search failed. Retry."))

        def show_batch():
            if not mutation.alive():
                return
            staged.clear()
            with staged:
                for index, row in enumerate(state["batch"]):
                    with ui.row().classes("w-full items-center"):
                        ui.label(state["labels"][index]).classes("grow").style("overflow-wrap:anywhere")
                        def remove(index=index):
                            if not mutation.alive() or mutation.busy or mutation.unresolved() or state["busy"]:
                                return
                            state["batch"].pop(index)
                            labels = [state["labels"][i] for i in sorted(state["labels"]) if i != index]
                            state["labels"] = dict(enumerate(labels))
                            invalidate()
                            show_batch()
                        ui.button(L("移除", "Remove"), on_click=remove).props("flat")
            review_button.set_enabled(bool(state["batch"]))

        def add():
            if not mutation.alive() or mutation.busy or mutation.unresolved():
                return
            if not publication.value or not slots.value or (not vacancy.value and not person.value):
                mutation.note(L("請選擇當值安排及人員，或選擇留空待安排。", "Choose a duty and person, or choose to leave it unassigned."))
                return
            source = next(row for row in state["page"]["publications"] if row["id"] == publication.value)
            cell = next(cell for cell in source["cells"] if cell["key"] == slots.value)
            chosen = None if vacancy.value else person.value
            retaining = chosen is not None and cell["personId"] == chosen and administrative.value
            if any(row["scheduleId"] == source["id"] and row["seat"] == cell["seat"] for row in state["batch"]):
                mutation.note(L("這個席位已加入本次修改。請先移除，再改選人員。",
                    "This seat is already in your changes. Remove it first to choose someone else."))
                return
            if cell["personId"] == chosen and not retaining:
                mutation.note(L("這個席位已留空，請選擇人員。", "This seat is already vacant. Choose an assignee.") if vacancy.value else
                    L("人選與原來相同。請改選人員。如需核對外隊當值重疊，請勾選「直接作行政安排」。",
                      "The person is already assigned. Choose someone else, or select Make a direct administrative arrangement to check an overlap with another team."))
                return
            state["labels"][len(state["batch"])] = f"{slots.options[slots.value]} → {state['people'].get(chosen, L('空缺', 'Vacant'))} · v{source['version']}"
            state["batch"].append({"scheduleId": source["id"], "version": source["version"], "seat": cell["seat"], "personId": chosen})
            invalidate()
            show_batch()
            mutation.note(L("只暫存於本頁，尚未更改當值。", "Staged on this page only; no duty changed."))

        async def review():
            if not mutation.alive() or mutation.busy or mutation.unresolved() or state["busy"] or (not state["batch"] and not request_ref):
                return
            invalidate()
            generation = state["generation"]
            try:
                batch = deepcopy(state["batch"])
                direct = bool(administrative.value)
                if retiring:
                    result = await run.io_bound(lambda: service.review_retirement(*request_ref))
                    if not mutation.alive() or generation != state["generation"]:
                        return
                    state.update(review={**result, "blockers": []}, command="request-close:"+uuid4().hex)
                    with impact:
                        from .member_exchanges import duty_label, status_label
                        ui.label(f"v{result['version']} · {status_label(result['status'], result['kind'])}")
                        for duty in result["assignments"]:
                            ui.label(duty_label(duty)).style("overflow-wrap:anywhere")
                        ui.label(L("結束這一宗申請並解除它的預留。已發布安排及原有同意歷史保持原狀。",
                                   "Close this request and release its reservations. Published duties and original consent history keep their existing values."))
                        for waiver in result["relatedWaivers"]:
                            ui.label(L("補當值紀錄更新後，相關的豁免申請亦會失效。", "Updating the return duty will also invalidate the linked waiver request.")
                                     + f" · v{waiver['version']}")
                        if result["obligationId"]:
                            ui.label(L("原有補當值責任仍然有效，可另作安排或申請豁免。",
                                       "The original return obligation remains available for coordination or explicit waiver.")
                                     + f" · v{result['obligationVersion']}")
                            ui.link(L("核對原有補當值紀錄", "Review the original return obligation"),
                                    f"/members/head/reciprocal/{result['obligationId']}")
                    mutation.note(L("已核對，尚未結束申請。", "Reviewed. The request is still pending."))
                    sync()
                    return
                if request_ref:
                    result = await run.io_bound(lambda: service.request_arrangement(*request_ref))
                else:
                    result = await run.io_bound(lambda: service.preview(batch, administrative=direct))
                if not mutation.alive() or generation != state["generation"]:
                    return
                if request_ref:
                    state["batch"] = result["changes"]
                state.update(review=result, command="occupancy:"+uuid4().hex)
                with impact:
                    for identity, version, _ in result["versions"]:
                        ui.label(f"{roster_label(identity)} · v{version} → v{version + 1}").style("overflow-wrap:anywhere")
                    source = result.get("requestSource")
                    if source:
                        from .member_exchanges import duty_label, status_label
                        ui.label(L("按原申請核對行政安排", "Administrative arrangement based on the original request")).classes("font-semibold")
                        ui.label(f"v{source['version']} · {status_label(source['status'], source['kind'])}").style("overflow-wrap:anywhere")
                        ui.label(L("本次只以管理員身份作正式安排。原申請的同意與審批歷史照實保留。",
                                   "This changes the official roster under administrator authority. The request keeps its actual consent and review history."))
                        if source["status"] == "WAITING_RECIPIENT":
                            ui.label(L("仍欠對方回覆。此安排由系統管理員明示決定。", "The counterpart has not replied. The System Administrator is explicitly deciding the arrangement."))
                        elif source["status"] == "WAITING_HEAD":
                            ui.label(L("原申請仍待審批。行政安排會保留既有審批紀錄。", "The original request is awaiting review. The administrative arrangement preserves its review history."))
                        if source["obligation"]:
                            item = source["obligation"]
                            ui.label(L("本次會更改正式當值安排。請另行核對補當值責任，原有補當值或恢復紀錄會保留。",
                                       "This changes official duties. Review the original obligation separately; its return and restoration history is retained.")
                                     + f" · v{item['version']}")
                            ui.link(L("核對原有補當值紀錄", "Review the original return obligation"),
                                    f"/members/head/reciprocal/{item['id']}")
                        for before, after in zip(source["before"], source["after"]):
                            display_people[after['personId']] = after['name']
                            ui.label(f"{duty_label(before)} → {after['name']}").style("overflow-wrap:anywhere")
                        for closed, cutoff, zh, en in (
                            (source["replyClosed"], source["replyCutoff"], "回覆期限已過", "Reply deadline passed"),
                            (source["finalClosed"], source["finalCutoff"], "套用期限已過", "Application cutoff passed"),
                        ):
                            if closed:
                                ui.label(f"{L(zh, en)} · {cutoff}")
                    for warning in result["procedureWarnings"]:
                        if warning["rule"] == "offline_agreement":
                            ui.label(L("普通代崗登記須有線下協議。本次由你直接決定人選。",
                                       "Ordinary cover registration needs an offline agreement. You are deciding this assignment directly."))
                            ui.label(f"{duty_label_for_key(warning['scheduleId'], warning['seat'])} · {person_name(warning['previousPerson'])} → {person_name(warning['nextPerson'])}").style("overflow-wrap:anywhere")
                            if warning["cutoffPassed"]:
                                ui.label(L("普通登記期限已過：", "Ordinary registration cutoff passed: ") + warning["cutoff"])
                        else:
                            from .member_exchanges import status_label
                            ui.label(f"v{warning['version']} · {status_label(warning['status'])}").style("overflow-wrap:anywhere")
                            ui.label(L("更改以下當值安排後，這宗申請會失效並解除其預留。原申請不會獲代為批准或同意。",
                                       "Changing these duties invalidates this request and releases its reservations. The request will not be approved or consented to on anyone’s behalf."))
                            if warning["cutoff"]:
                                ui.label(L("申請最後期限：", "Request deadline: ") + warning["cutoff"])
                            for item in warning["seats"]:
                                ui.label(duty_label_for_key(item['scheduleId'], item['seat'])).style("overflow-wrap:anywhere")
                    from nicegui_app.ui.external_overlap import render_overlaps
                    render_overlaps(result["externalOverlaps"])
                    for conflict in result["conflicts"]:
                        labels = {"consecutive_day": L("連續日期當值衝突", "Consecutive-day duty conflict"),
                            "same_day": L("同日當值衝突", "Same-day duty conflict"), "time_overlap": L("時段重疊", "Overlapping time"),
                            "external_overlap": L("外隊正式當值重疊", "External hard duty overlap"),
                            "qualification": L("不符合崗位資格", "Duty eligibility not met"),
                            "availability": L("此日期不可當值", "Unavailable on this date"), "leave": L("此日期有請假", "Leave on this date")}
                        ui.label(" · ".join(labels[rule] for rule in conflict["rules"])).classes("font-semibold").props("data-testid=occupancy-rule")
                        for assignment in conflict["assignments"]:
                            post_label = result.get('sourcePostLabels', {}).get(assignment[0], {}).get(assignment[1][1]) or result.get('postLabels', {}).get(assignment[1][1])
                            post_label_zh = result.get('sourcePostLabelsZh', {}).get(assignment[0], {}).get(assignment[1][1]) or result.get('postLabelsZh', {}).get(assignment[1][1])
                            ui.label(f"{date_range_text(assignment[1][0], assignment[1][0])} · {business_label(parse_business_id(assignment[1][1]), post_label, post_label_zh)} · {assignment[1][2]} · {person_name(assignment[2])}").style("overflow-wrap:anywhere")
                    for blocker in result["blockers"]:
                        message = L("沒有新例外，請使用一般調整。", "No new exception; use ordinary adjustment.") if blocker == "no_new_occupancy_exception" else L("隊籍、當值安排、跨隊安排或其他規則仍未符合要求；請處理後重新核對。", "Membership, duty arrangements, external duties or other rules still prevent this change. Resolve these issues and review again.")
                        if blocker == "review_pending_request_override":
                            message = L("本次會令待辦失效。如要直接作行政決定，請選「直接作行政安排」再核對。",
                                        "This change invalidates a pending request. Select direct administrative arrangement and review again to proceed.")
                        if blocker == "external_overlap_requires_administrative_scope":
                            message = L("請先選用當屆導學風紀隊工作範圍及「直接作行政安排」，再核對確切跨隊重疊。",
                                        "Select the current Study workspace and direct administrative arrangement, then review the exact external overlap again.")
                        elif blocker == "training_required":
                            message = L("人選在當值日未有有效培訓紀錄。請選擇已完成培訓的人員。",
                                        "The selected member has no valid training record on the duty date. Choose a trained member.")
                        elif blocker == "retained_duty_has_no_new_external_overlap":
                            message = L("維持原人選只可核對尚未確認的外隊正式重疊。", "Keeping the same assignee is available only for a hard overlap still requiring review.")
                        ui.label(message).props("role=alert")
                    if not result["blockers"] and result["dutiesChanged"]:
                        ui.label(L("確認後通知受影響風紀及獲授權的相關隊伍 Head。外隊原安排保持原狀。",
                                   "Confirmation notifies affected prefects and eligible Heads of the relevant teams. The external assignments keep their existing values."))
                    elif not result["blockers"]:
                        ui.label(L("本次會儲存已核對的例外，原當值人員和時段維持原狀。", "This records the exact exception for the existing assignee and time."))
                mutation.note(L("影響已核對，尚未提交。", "Impact reviewed; not committed."))
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("版本或權限已變更；暫存保留，請重新載入及核對。", "Version or authority changed. Staged input retained; reload and review."))

        async def apply():
            reviewed = state["review"]
            if not mutation.alive() or state["busy"] or mutation.blocked() or not reviewed or reviewed["blockers"] or not consent.value:
                return
            captured, batch = deepcopy(reviewed), deepcopy(state["batch"])
            command, generation = state["command"], state["generation"]
            state["busy"] = True
            sync()
            try:
                final_reason = await ui.run_javascript(f"(() => {{const el=document.getElementById('c{reason.id}'); return (el?.matches('textarea') ? el : el?.querySelector('textarea'))?.value;}})()")
                if not isinstance(final_reason, str):
                    raise ValueError('The reason field is unavailable.')
            except PermissionError:
                mutation.deny()
            except Exception:
                state["busy"] = False
                mutation.note(L("未能讀取目前原因；尚未送出，請保留內容再試。", "Could not read the current reason; not dispatched. Keep input and retry."))
                sync()
                return
            if not mutation.alive() or generation != state["generation"]:
                state["busy"] = False
                sync()
                return
            async def presented(result):
                if not mutation.alive() or generation != state["generation"]:
                    return
                state.update(batch=[], labels={}, review=None, command=None)
                consent.set_value(False)
                show_batch()
                impact.clear()
                with impact:
                    if retiring:
                        ui.label(L("已結束申請並解除預留。", "Request closed and reservations released.")
                                 + f" · v{result['version']}")
                        for waiver in result["retiredWaivers"]:
                            ui.label(L("相連豁免提案已失效", "Linked waiver proposal invalidated")
                                     + f" · v{waiver['version']}")
                        if result["obligation"]:
                            obligation = result["obligation"]
                            ui.link(L("核對原有補當值紀錄", "Review the original return obligation"),
                                    f"/members/head/reciprocal/{obligation['id']}")
                    for row in result["publications"]:
                        ui.label(f"{roster_label(row['scheduleId'])} · v{row['version']}").style("overflow-wrap:anywhere")
                    for row in result.get("invalidatedRequests", []):
                        ui.label(L("申請已失效，預留已解除", "Request invalidated and reservations released")
                                 + f" · v{row['version']}").style("overflow-wrap:anywhere")
                await ui.run_javascript("document.querySelector('[data-testid=occupancy-status]')?.focus()")
            try:
                if retiring:
                    await mutation.submit(service.retire_request, (captured["id"],), dict(
                        version=captured["version"], fingerprint=captured["fingerprint"], confirmed=True,
                        command_id=command, reason=final_reason),
                        expected={"kind": "request_retirement", "review": captured}, after=presented, result_path=None)
                    return
                await mutation.submit(service.apply, (batch,), dict(fingerprint=captured["fingerprint"],
                    confirmed=True, command_id=command, reason=final_reason, administrative=captured["administrative"],
                    request_ref=request_ref),
                    expected={"kind":"occupancy", "review":captured}, after=presented, result_path=None)
            finally:
                state["busy"] = False
                sync()


        publication = ui.select(publications(initial), label=L("已發布更表", "Published roster"), with_input=True,
            on_change=choose_publication).classes("sy-choice-wrap w-full").props("data-testid=occupancy-publication", remove="hide-selected fill-input")
        with ui.row().classes("gap-2"):
            pager = ChoicePager(load, initial["hasNext"])
            reload = ui.button(L("重新載入", "Reload"), on_click=lambda: load(state["page"]["page"])).props("outline")
        slots = ui.select({}, label=L("崗位", "Duty post"), with_input=True, on_change=clear_people).classes("sy-choice-wrap w-full").props("data-testid=occupancy-seat", remove="hide-selected fill-input")
        with ui.row().classes("w-full items-center"):
            search = ui.input(L("搜尋人員", "Search people")).classes("grow").props("data-testid=occupancy-search")
            clear_suggestions = attach_suggestions(search, suggest_people, scope=seat_scope,
                submit=search_people, active=lambda: not request_ref and mutation.alive() and not mutation.navigation_locked() and not state["busy"])
            slots.on_value_change(lambda _: clear_suggestions())
            search_button = ui.button(L("搜尋", "Search"), on_click=search_people).props("outline data-testid=occupancy-search-button")
        person = ui.select({}, label=L("新安排人員", "New assigned person"), with_input=True).classes("sy-choice-wrap w-full").props("data-testid=occupancy-person", remove="hide-selected fill-input")
        search.on_value_change(lambda _: clear_people())
        vacancy = ui.checkbox(L("明確留空", "Explicit vacancy"))
        add_button = ui.button(L("加入本次修改", "Stage this change"), on_click=add).props("outline data-testid=occupancy-add")
        staged = ui.column().classes("w-full gap-2")
        administrative = ui.checkbox(L("直接作行政安排",
                                          "Make a direct administrative arrangement"),
                                     on_change=invalidate)
        reason = ui.textarea(L("原因（選填）", "Reason (optional)")).classes("w-full").props("autogrow rows=2 maxlength=2000")
        review_button = ui.button(L("核對整組影響", "Review complete impact"), on_click=review).props("outline data-testid=occupancy-review")
        review_button.disable()
        impact = ui.column().classes("w-full gap-2")
        consent = ui.checkbox(L("我以系統管理員身份確認以上例外及對正式更表的影響", "As System Administrator, I confirm the listed exceptions and changes to the published roster"),
            on_change=sync).props("data-testid=occupancy-confirm")
        submit = ui.button(L("確認行政例外", "Confirm administrative exception"), on_click=apply).props("data-testid=occupancy-submit")
        submit.disable()
        if retiring:
            consent.set_text(L("我以系統管理員身份確認結束這宗申請", "As System Administrator, I confirm closing this request"))
            submit.set_text(L("確認結束申請", "Confirm request closure"))
        if selected_publication:
            publication.set_value(selected_publication)
        if request_ref:
            for control in (publication, slots, search, search_button, person, vacancy, add_button, administrative,
                            pager.row, reload):
                control.set_visibility(False)
            review_button.enable()
            await review()
