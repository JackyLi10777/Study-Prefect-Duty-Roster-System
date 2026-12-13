"""Bounded, explicit identity selection shared by file, pasted and photo imports."""
from nicegui import ui, run
from nicegui_app.ui.components import dialog
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.page_shared import _delete_dialog_after_close
from nicegui_app.ui.person_labels import directory_person_options


async def review_import_identities(workflow, rows, *, lifetime=None):
    if lifetime is not None and not lifetime.alive():
        return None
    initial = await run.io_bound(lambda: workflow.preview_prefect_import(rows))
    if lifetime is not None and not lifetime.alive():
        return None
    people = await run.io_bound(workflow.prefects)
    if lifetime is not None and not lifetime.alive():
        return None
    people_labels = directory_person_options(people)
    identity_options = {"create": L("建立獨立新身份", "Create a separate new person"), **people_labels}
    choices = [row["choice"] for row in initial["rows"]]
    state = {"page": 0, "generation": 0, "review": None}
    with dialog(title=L("確認匯入身份", "Confirm import identities"),
            description=L("不會依姓名合併。重用已有身份不會覆寫職務、可當值日、帳戶或權限。",
                "Names are not matched automatically. Reusing a person leaves roles, availability, accounts and permissions unchanged."),
            test_id="import-identity-dialog", presentation="sheet") as sheet:
        if lifetime is not None:
            lifetime.own_dialog(sheet)

        def alive():
            return not sheet.is_deleted and (lifetime is None or lifetime.alive())

        status = ui.label().props("role=status aria-live=polite data-testid=import-identity-status")
        body = ui.column().classes("w-full gap-3")

        def changed():
            if not alive():
                return
            state["generation"] += 1
            state["review"] = None
            confirm.disable()
            status.set_text(L("尚未保存；請核對目前選擇。", "Not saved; review the current choices."))

        def choose(index, value):
            if not alive():
                return
            choices[index] = value
            changed()

        def render():
            if not alive():
                return
            body.clear()
            with body:
                for row in initial["rows"][state["page"]*20:(state["page"]+1)*20]:
                    index = row["row"]
                    ui.label(f"{index+1}. {row['name']} · {row['className']}").classes("font-semibold")
                    if row["mappingVersion"] is not None:
                        ui.label(people_labels.get(row["personId"], row["existingName"])).props(f"data-testid=import-mapped-{index}")
                    else:
                        ui.select(identity_options, label=L("新建或重用已有身份", "Create or reuse an existing person"),
                            value=choices[index], with_input=True,
                            on_change=lambda e, i=index: choose(i, e.value)).classes("sy-choice-wrap w-full").props(f"clearable data-testid=import-person-{index}", remove="hide-selected fill-input")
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
                    L("仍有未選身份的列。", "Some rows still need an identity choice."))
            except PermissionError:
                if lifetime is not None:
                    lifetime.deny()
                elif alive():
                    status.set_text(L("權限已失效，請重新登入。", "Access expired; sign in again."))
            except Exception:
                if not alive():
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

        ui.button(L("未選的列全部新建", "Create new people for unselected rows"), on_click=create_unmatched).props("outline data-testid=import-create-unmatched")
        with ui.row().classes("w-full gap-2 flex-wrap"):
            previous = ui.button(L("上一頁", "Previous"), on_click=lambda: move(-1)).props("flat")
            following = ui.button(L("下一頁", "Next"), on_click=lambda: move(1)).props("flat")
        with ui.row().classes("w-full gap-2 flex-wrap"):
            ui.button(L("取消", "Cancel"), on_click=lambda: sheet.submit(None)).props("flat")
            review_button = ui.button(L("核對選擇", "Review choices"), on_click=review).props("outline data-testid=import-review-identities")
            confirm = ui.button(L("確認身份並匯入", "Confirm identities and import"), on_click=accept).props("data-testid=import-confirm-identities")
            confirm.disable()
        render()
    _delete_dialog_after_close(sheet)
    try:
        value = await sheet
        return value if alive() else None
    finally:
        if lifetime is not None:
            lifetime.release_dialog(sheet)
