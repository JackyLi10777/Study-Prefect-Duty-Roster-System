"""Bounded, explicit identity selection shared by file, pasted and photo imports."""
from nicegui import ui, run
from nicegui_app.services.workflow_types import WorkflowError
from nicegui_app.ui.components import dialog
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.page_shared import _delete_dialog_after_close
from nicegui_app.ui.person_labels import directory_person_options


async def review_import_identities(workflow, rows, *, lifetime=None):
    if lifetime is not None and not lifetime.alive():
        return None
    try:
        initial = await run.io_bound(lambda: workflow.preview_prefect_import(rows))
        if lifetime is not None and not lifetime.alive():
            return None
        people = await run.io_bound(workflow.prefects)
    except PermissionError:
        if lifetime is not None:
            lifetime.deny()
        else:
            ui.notify(L("權限已失效，請重新登入。", "Access expired. Sign in again."), type="warning")
        return None
    except WorkflowError:
        if lifetime is None or lifetime.alive():
            ui.notify(L("未能配對現有記錄。請核對名冊及來源欄位，再重新預覽。",
                        "Could not match existing records. Check the directory and source columns, then preview again."),
                      type="warning")
        return None
    if lifetime is not None and not lifetime.alive():
        return None
    people_labels = directory_person_options(people)
    identity_options = {"create": L("建立獨立新身份", "Create a separate new person"), **people_labels}
    choices = [row["choice"] for row in initial["rows"]]
    state = {"page": 0, "generation": 0, "review": None}
    fresh = not people and all(row["mappingVersion"] is None for row in initial["rows"])
    with dialog(title=L(f"核對匯入名單 · {len(rows)} 人", f"Review import · {len(rows)}"),
            description=L("新建記錄前，請核對姓名及班別。",
                          "Check names and classes before creating records.") if fresh else
                        L("同名風紀須分開核對。沿用現有記錄會保留職務、可當值日、帳戶及權限。",
                          "Check namesakes separately. Existing records keep their roles, availability, accounts and permissions."),
            test_id="import-identity-dialog", presentation="sheet") as sheet:
        if lifetime is not None:
            lifetime.own_dialog(sheet)

        def alive():
            return not sheet.is_deleted and (lifetime is None or lifetime.alive())

        status = ui.label().props("role=status aria-live=polite data-testid=import-identity-status")
        body = ui.column().classes("w-full gap-0")

        def changed():
            if not alive():
                return
            state["generation"] += 1
            state["review"] = None
            confirm.disable()
            batch.set_enabled(None in choices)
            status.set_text(L("已選擇全部新建，請核對。", "All marked as new. Review your choices.") if fresh else
                            L("選擇已更改，請重新核對。", "Choices changed. Review again."))

        def choose(index, value):
            if not alive():
                return
            choices[index] = value
            changed()

        def render():
            if not alive():
                return
            body.clear()
            start = state["page"] * 20
            end = min(start + 20, len(rows))
            count.set_text(f"{start+1}–{end} / {len(rows)}")
            with body, ui.element("div").classes("sy-import-match-list").props(
                'tabindex=0 role=region aria-label="' + L("匯入名單", "Directory entries") + '"'
            ):
                for row in initial["rows"][start:end]:
                    index = row["row"]
                    name = f"{index+1}. {row['name']}"
                    person = name + " · " + row['className']
                    with ui.element("div").classes("sy-import-match-row"):
                        ui.label(name if fresh else person).classes("font-semibold")
                        if fresh:
                            ui.label(row["className"]).classes("text-right")
                        elif row["mappingVersion"] is not None:
                            ui.label(people_labels.get(row["personId"], row["existingName"])).props(f"data-testid=import-mapped-{index}")
                        else:
                            label = L("新建或沿用", "New or existing")
                            ui.select(identity_options, label=label, value=choices[index], with_input=True,
                                on_change=lambda e, i=index: choose(i, e.value)).classes("sy-choice-wrap w-full").props(
                                f'clearable data-testid=import-person-{index} aria-label="{attr(person+" · "+label)}"',
                                remove="hide-selected fill-input")
            previous.set_enabled(state["page"] > 0)
            following.set_enabled((state["page"]+1)*20 < len(rows))

        def create_unmatched():
            if not alive():
                return
            for row in initial["rows"]:
                if choices[row["row"]] is None:
                    choices[row["row"]] = "create"
            changed()
            render()

        def move(delta):
            if not alive():
                return
            state["page"] += delta
            render()

        async def review():
            if not alive():
                return
            generation = state["generation"]
            current = list(choices)
            state["review"] = None
            confirm.disable()
            review_button.disable()
            try:
                result = await run.io_bound(lambda: workflow.preview_prefect_import(rows, identity_choices=current))
                if not alive() or generation != state["generation"]:
                    return
                state["review"] = result if result["ready"] else None
                confirm.set_enabled(result["ready"])
                count = sum(row["effect"] == "create" for row in result["rows"])
                status.set_text(L(f"新建 {count} 人，重用 {len(rows)-count} 人。請確認。",
                    f"Create {count}; reuse {len(rows)-count}. Confirm the selection.") if result["ready"] else
                    L("請為餘下的風紀選擇新建或沿用記錄。", "Choose a new or existing record for each remaining prefect."))
            except PermissionError:
                if lifetime is not None:
                    lifetime.deny()
                elif alive():
                    status.set_text(L("權限已失效，請重新登入。", "Access expired; sign in again."))
            except Exception:
                if not alive() or generation != state["generation"]:
                    return
                status.set_text(L("核對失敗，選擇已保留；請重試。", "Review failed; choices are retained. Retry."))
            finally:
                if alive():
                    review_button.enable()

        def accept():
            if not alive():
                return
            if state["review"] is not None:
                sheet.submit({"identity_choices": list(choices), "identity_fingerprint": state["review"]["fingerprint"]})

        batch = ui.button(L("全部新建", "Create all as new") if fresh else
                          L("為未選的風紀新建記錄", "Create records for the rest"),
                          on_click=create_unmatched).props("outline data-testid=import-create-unmatched")
        batch.set_enabled(None in choices)
        batch.set_visibility(any(row["mappingVersion"] is None for row in initial["rows"]))
        with ui.row().classes("w-full items-center justify-between gap-1") as pager:
            previous = ui.button(L("上一頁", "Previous"), on_click=lambda: move(-1)).props("flat")
            count = ui.label().classes("text-sm").props("aria-live=polite")
            following = ui.button(L("下一頁", "Next"), on_click=lambda: move(1)).props("flat")
        pager.set_visibility(len(rows) > 20)
        with ui.row().classes("w-full gap-2 flex-wrap"):
            ui.button(L("取消", "Cancel"), on_click=lambda: sheet.submit(None)).props("flat")
            review_button = ui.button(L("核對選擇", "Review choices"), on_click=review).props("outline data-testid=import-review-identities")
            confirm = ui.button(L("確認匯入", "Confirm import"), on_click=accept).props("data-testid=import-confirm-identities")
            confirm.disable()
        render()
    _delete_dialog_after_close(sheet)
    try:
        value = await sheet
        return value if alive() else None
    finally:
        if lifetime is not None:
            lifetime.release_dialog(sheet)
