"""Synthetic integration console, not a real external-team connection."""
from nicegui_app.ui.backup_presentation import backup_label
import json
from uuid import uuid4
from nicegui import ui, run
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import surface, L
from nicegui_app.ui.member_mutation import remove_protected_content
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.reference_details import reference_details


def coverage_label(code):
    return {
        "fresh_complete": L("僅所列日期及類型完整", "Complete only for declared dates and statuses"),
        "partial": L("部分資料；省略不代表取消", "Partial; omission is not cancellation"),
        "stale": L("資料已過期；已知當值仍保留", "Stale; known duties remain recorded"),
        "future_observation": L("觀測時間在未來，需核對來源時鐘", "Future observation; reconcile source clock"),
        "timezone_mismatch": L("時區不符，需核對設定", "Timezone mismatch; reconcile configuration"),
        "missing": L("未提供覆蓋資料", "Coverage not provided"),
    }[code]


@ui.page("/members/security/coordination")
async def phase_b():
    with surface(L("跨隊伍資料核對", "Cross-team source review")) as protected:
        ui.label(L("跨隊伍資料核對", "Cross-team source review")).classes("text-2xl font-semibold")
        if not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L("系統管理", "System administration"), "/members/security/manage").classes("min-h-11")
        try:
            service = get_member_portal().phase_b()
            initial = await run.io_bound(service.page)
        except PermissionError:
            ui.label(L("只有現任 Head 可核對跨隊伍資料。", "Only a current Head can review cross-team data.")).props("role=alert data-testid=phase-b-denied")
            return
        except Exception:
            ui.label(L("暫時無法載入跨隊伍資料。", "Cross-team data is unavailable.")).props("role=alert")
            ui.button(L("重新載入", "Reload"), on_click=ui.navigate.reload).props("outline")
            return
        ui.label(L("這裏只用模擬資料。即使找不到衝突，仍須向其他隊伍核對實際安排。",
            "This page uses sample data only. Check with the other teams even if no conflicts appear here.")).props("role=note")
        state = {"review": None, "batch": None, "bindings": None, "command": None, "busy": False}
        listing = ui.column().classes("w-full gap-2")
        def show(data):
            listing.clear()
            with listing:
                if not data["sources"]:
                    ui.label(L("尚無已提交來源。", "No committed source yet."))
                for item in data["sources"]:
                    with ui.column().classes("w-full py-3 gap-1 border-b").props("data-testid=phase-b-source"):
                        ui.label(f"{item['namespace']} · v{item['revision']}").style("overflow-wrap:anywhere")
                        ui.label(coverage_label(item["coverageState"]))
                        coverage = item["coverage"]
                        ui.label(f"{date_range_text(coverage['start'], coverage['end'])} · {coverage['timezone']}")
                        ui.label(L("有效當值 / 暫留：", "Hard duties / soft reservations: ")+f"{len(item['hard'])} / {len(item['soft'])}")
                        ui.label(L("未匹配身份：", "Unmapped assignments: ")+str(len(item["unmatchedAssignments"])))
                        count = {key: sum(row["resolution"] == key for row in item["conflicts"])
                                 for key in ("needs_coordination", "administrator_exception", "soft_warning")}
                        ui.label(L("待協調／已確認行政例外／暫留提示", "Needs coordination / accepted exceptions / soft warnings")
                                 + f" · {count['needs_coordination']} / {count['administrator_exception']} / {count['soft_warning']}")
                        if item["conflicts"]:
                            with ui.expansion(L("查看確切重疊", "View exact overlaps")).classes("w-full"):
                                from nicegui_app.ui.external_overlap import render_overlaps
                                labels = {
                                    "needs_coordination": L("待協調", "Needs coordination"),
                                    "administrator_exception": L("已確認行政例外，兩邊當值仍有效", "Administrative exception confirmed; both duties remain effective"),
                                    "soft_warning": L("暫留提示", "Soft warning"),
                                }
                                for conflict in item["conflicts"]:
                                    ui.label(labels[conflict["resolution"]] + f" · v{conflict['version']}").classes("font-medium")
                                    status = conflict["status"]
                                    render_overlaps([{**conflict, status: [conflict["external"]],
                                                      "soft" if status == "hard" else "hard": []}])
                        if item["missingConfiguration"]:
                            ui.label(L("尚缺已確認的協作時區設定。", "Confirmed coordination timezone is missing.")).props("role=alert")
        show(initial)
        def denied():
            state.update(review=None, batch=None, bindings=None, command=None)
            if not protected.is_deleted:
                remove_protected_content(protected)

        async def reload():
            if state["busy"]:
                return
            busy(True)
            try:
                show(await run.io_bound(service.page))
            except PermissionError:
                denied()
            except Exception:
                status.set_text(L("暫時無法核對來源，請稍後重試。", "Could not check the source. Try again later."))
            finally:
                busy(False)
        refresh = ui.button(L("重新核對狀態", "Refresh source status"), on_click=reload).props("outline data-testid=phase-b-refresh")
        ui.separator()
        ui.label(L("匯入模擬安排", "Import sample duties")).classes("text-lg font-medium")
        ui.label(L("請貼上 service-weave.phase-b/1 格式的資料。匯入不會建立帳戶或傳送資料。已有的身份配對須在「身份更正」修改。",
            "Paste data in service-weave.phase-b/1 format. Importing does not create accounts or send data. Use identity correction to change an existing match."))
        def invalidate():
            if state["busy"]:
                return
            state.update(review=None, batch=None, bindings=None, command=None)
            confirm.set_value(False)
            commit.disable()
            impact.clear()
        raw = ui.textarea(L("來源契約 JSON", "Source contract JSON"), on_change=lambda _: invalidate()).classes("w-full").props("data-testid=phase-b-contract maxlength=500000")
        bindings = ui.textarea(L("新身份映射 JSON（sourceKey、personId）", "New identity mappings JSON (sourceKey, personId)"), value="[]",
            on_change=lambda _: invalidate()).classes("w-full").props("data-testid=phase-b-bindings maxlength=200000")
        impact = ui.column().classes("w-full gap-1").props("data-testid=phase-b-impact")
        confirm = ui.checkbox(L("已核對合成來源、身份及已知衝突；不更改現有發布安排", "I reviewed the synthetic source, identities and known conflicts; existing publications stay unchanged"))
        confirm.props("data-testid=phase-b-confirm")
        status = ui.label().classes("w-full").style("overflow-wrap:anywhere").props("role=status aria-live=polite tabindex=-1 data-testid=phase-b-status")
        receipt = ui.column().classes("w-full gap-1")
        def busy(value):
            if listing.is_deleted:
                return
            state["busy"] = value
            for control in (raw, bindings, confirm, review_button, refresh):
                control.set_enabled(not value)
            commit.set_enabled(not value and state["review"] is not None and bool(confirm.value))
        async def review():
            if state["busy"]:
                return
            busy(True)
            try:
                values = await ui.run_javascript("['phase-b-contract','phase-b-bindings'].map(id=>{const e=document.querySelector('[data-testid='+id+']');return e?.value ?? e?.querySelector('textarea')?.value})")
                parsed, mapping = json.loads(values[0]), json.loads(values[1])
                result = await run.io_bound(lambda: service.preview(parsed, bindings=mapping))
                state.update(review=result, batch=parsed, bindings=mapping, command="phase-b:"+uuid4().hex)
                impact.clear()
                with impact:
                    ui.label(coverage_label(result["coverageState"]))
                    ui.label(L("已發布安排保持不變；已知衝突需另行協調。", "Published duties stay unchanged; known conflicts need separate coordination."))
                    ui.label(L("有效 / 暫留 / 未匹配：", "Hard / soft / unmapped: ")+f"{len(result['hard'])} / {len(result['soft'])} / {len(result['unmatchedAssignments'])}")
                    from nicegui_app.ui.external_overlap import clock
                    for conflict in result["conflicts"]:
                        day, post, number = conflict["local"][1]
                        start, end = conflict["external"]["minutes"]
                        kind = (L("外隊正式當值", "External duty") if conflict["status"] == "hard"
                                else L("外隊暫時保留", "External reservation"))
                        with ui.column().classes("w-full gap-1 py-2").props("data-testid=phase-b-overlap"):
                            ui.label(f"{conflict['name']} · {date_range_text(day, day)} · {business_label(post)} #{number}").classes("font-medium")
                            ui.label(f"{kind} · " + L("重疊", "Overlap") + f" {clock(start)}–{clock(end)}")
                confirm.set_value(False)
                status.set_text(L("影響已核對，尚未提交。", "Impact reviewed; not committed."))
            except PermissionError:
                denied()
            except (ValueError, KeyError, TypeError):
                state["review"] = None
                status.set_text(L("契約或身份不完整，請核對輸入。", "Contract or identity is incomplete; review the input."))
            except Exception:
                state["review"] = None
                status.set_text(L("來源或權限已變更，請重新核對。", "Source or authority changed; review again."))
            finally:
                busy(False)
        async def apply():
            if state["busy"] or state["review"] is None or not confirm.value:
                return
            busy(True)
            try:
                result = await run.io_bound(lambda: service.receive(state["batch"], bindings=state["bindings"],
                    fingerprint=state["review"]["fingerprint"], confirmed=True, command_id=state["command"]))
            except PermissionError:
                denied()
            except Exception:
                status.set_text(L("未能確認是否已儲存。請先重新核對狀態，切勿重複提交。", "Could not confirm the save. Refresh the status before trying again."))
            else:
                state["review"] = None
                confirm.set_value(False)
                message = (L("合成來源已提交；通知已記錄。", "Synthetic source committed; notifications recorded.")
                    + f" v{result['revision']} · " + backup_label(result, L("備份已核對", "Backup verified"), L("備份待修復", "Backup repair pending")))
                status.set_text(message)
                receipt.clear()
                with receipt:
                    reference_details((L("指令編號", "Command ID"), result["commandId"]))
                try:
                    show(await run.io_bound(service.page))
                except PermissionError:
                    denied()
                    return
                except Exception:
                    status.set_text(message + L(" 清單未更新，請按「重新核對狀態」。",
                                                " List not refreshed. Select Refresh source status."))
                ui.run_javascript("document.body.dataset.syFormDirty = 'false'; document.querySelector('[data-testid=phase-b-status]')?.focus()")
            finally:
                busy(False)
        review_button = ui.button(L("核對來源影響", "Review source impact"), on_click=review).props("outline data-testid=phase-b-review")
        commit = ui.button(L("確認保存合成資料", "Confirm synthetic intake"), on_click=apply).props("data-testid=phase-b-submit")
        commit.disable()
        confirm.on_value_change(lambda _: commit.set_enabled(not state["busy"] and state["review"] is not None and bool(confirm.value)))
