"""Local first-binding UI; no mailbox ownership or Head approval is fabricated."""
from uuid import uuid4

from nicegui import run, ui

from nicegui_app.runtime import get_member_portal
from nicegui_app.services.member_setup import MemberMappingError
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.i18n import toggle_locale
from nicegui_app.ui.member_surface import L, surface


@ui.page("/members/setup")
async def member_setup():
    with surface(L("成員信箱設定", "Member mailbox setup")):
        client = ui.context.client
        ui.label(L("成員信箱設定", "Member mailbox setup")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        try:
            portal = get_member_portal()
            data = await run.io_bound(portal.setup_directory)
            collection_options = await run.io_bound(portal._setup_actions().collection_options)
        except Exception:
            ui.label(L("此設定只供受信任的本機維護身份使用。管理員、Head、成員或訪客登入均不能使用此入口。",
                "Only the trusted local maintenance identity can use this setup. Administrator, Head, member and guest sign-in do not grant access.")).props("role=alert data-testid=setup-denied")
            return
        ui.link(L("返回存取控制台", "Back to access control"), "/access-control").classes("min-h-11")
        ui.label(L("選定正式名冊中的一人，核對獲授權信箱，再確認保存。此處不寄信、不驗證信箱、不啟用帳戶，也不授予 Head。",
            "Select one official directory record, review its authorized mailbox, then save. This sends no email, verifies no mailbox, activates no account and grants no Head authority."))
        ui.label(L("僅可建立首次映射；已設定信箱的更換、帳戶復原及權限變更需另行受控處理。",
            "First binding only. Rebinding, account recovery and authority changes require a separate controlled process.")).classes("text-sm")
        editor_slot = ui.column().classes("w-full gap-3")
        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=setup-status").style("overflow-wrap:anywhere")
        selected, review, command = None, None, None
        busy, binding, switching = False, False, False
        editor = {}
        page_number, query_generation = 1, 0
        results = None
        row_buttons = []
        collection_mode = ''
        collection_page = 1

        async def focus_status():
            with client:
                await ui.run_javascript("document.querySelector('[data-testid=setup-status]')?.focus()")

        def changed():
            nonlocal review, command
            if binding:
                return
            review, command = None, None
            editor["preview"].clear()
            editor["consent"].set_value(False)
            status.set_text(L("本頁輸入尚未保存；請重新核對。", "Input is not saved; review it again."))
            enabled()

        def enabled():
            for control in (search, search_button, filters, previous, following, language,
                            collection_choice, collection_previous, collection_next, *row_buttons):
                control.set_enabled(not busy)
            filters.set_enabled(not busy and not collection_mode)
            collection_previous.set_enabled(not busy and collection_page > 1)
            collection_next.set_enabled(not busy and collection_page * 20 < collection_options['total'])
            previous.set_enabled(not busy and page_number > 1)
            following.set_enabled(not busy and page_number*20 < data["total"])
            if not editor:
                return
            unbound = selected is not None and selected["status"] == "unmapped"
            editor["email"].set_enabled(not busy and unbound)
            editor["review_button"].set_enabled(not busy and unbound and bool((editor["email"].value or "").strip()))
            editor["consent"].set_enabled(not busy and review is not None)
            editor["save"].set_enabled(not busy and unbound and review is not None and editor["consent"].value is True)
            editor["refresh"].set_enabled(not busy and selected is not None)

        def dirty():
            return selected is not None and selected["status"] == "unmapped" and bool((editor["email"].value or "").strip())

        def explain(error):
            if isinstance(error, MemberMappingError):
                return L("此信箱已有映射；請核對來源，不會合併人員或重綁帳戶。", "This mailbox is already mapped. Check the source; no people are merged or rebound.")
            if isinstance(error, WorkflowConflictError):
                return L("名冊版本或信箱狀態已改變。輸入保留；請刷新名冊版本再核對。", "Directory version or mapping changed. Input retained; refresh the directory record and review again.")
            if isinstance(error, ValueError):
                return L("請輸入有效的授權信箱，並核對及明確確認。", "Enter a valid authorized mailbox, review it and explicitly confirm.")
            return L("未能確認完成。輸入及重試指令保留；請核對身份、連線或維護狀態後重試。", "Completion could not be confirmed. Input and retry identity retained; check access, connection or maintenance and retry.")

        async def prepare():
            nonlocal review, command, busy
            if busy or selected is None:
                return
            busy = True
            enabled()
            try:
                if collection_mode:
                    result = await run.io_bound(lambda: portal._setup_actions().preview_collection_email(
                        collection_mode, selected['id'], editor['email'].value,
                        expected_person_version=selected['personVersion'], expected_membership_version=selected['membershipVersion']))
                else:
                    result = await run.io_bound(lambda: portal.preview_member_email(selected["id"], editor["email"].value,
                        expected_version=selected["version"]))
                review, command = result, f"member-mailbox:{uuid4().hex}"
                editor["consent"].set_value(False)
                editor["preview"].clear()
                with editor["preview"]:
                    ui.label(L("核對映射 · 尚未保存", "Review mapping · not saved")).classes("font-semibold")
                    ui.label(f"{result['name']} · {result['form']} · {result['className']}").style("overflow-wrap:anywhere")
                    ui.label(result["email"]).style("overflow-wrap:anywhere").props("data-testid=setup-reviewed-email")
                    ui.label(L("保存授權信箱，等待本人真正驗證後自行啟用。", "Save the authorized mailbox; its owner must genuinely verify before self-activation."))
                status.set_text(L("請核對人員與信箱，再確認保存。", "Review the person and mailbox, then confirm saving."))
            except Exception as error:
                status.set_text(explain(error))
            finally:
                busy = False
                enabled()
            await focus_status()

        async def save():
            nonlocal busy, selected
            if busy or review is None or editor["consent"].value is not True:
                return
            busy = True
            enabled()
            try:
                if collection_mode:
                    result = await run.io_bound(lambda: portal._setup_actions().save_collection_email(
                        collection_mode, selected['id'], editor['email'].value,
                        expected_person_version=selected['personVersion'], expected_membership_version=selected['membershipVersion'],
                        preview_fingerprint=review['fingerprint'], confirmed=editor['consent'].value is True, command_id=command))
                else:
                    result = await run.io_bound(lambda: portal.save_member_email(selected["id"], editor["email"].value,
                        expected_version=selected["version"], preview_fingerprint=review["fingerprint"],
                        confirmed=editor["consent"].value is True, command_id=command))
                selected = {**selected, "email": review["email"], "status": "mailbox_saved"}
                editor["state"].set_text(L("授權信箱已保存；不代表本人已驗證或帳戶已啟用。", "Authorized mailbox saved; ownership is not yet verified and no account was activated."))
                editor["email"].set_enabled(False)
                status.set_text(L("映射已保存。", "Mapping saved.") + f" {result['commandId']} · "
                    + (L("備份待處理，先處理恢復提示。", "Backup pending; resolve recovery admission first.") if result["backupStatus"] == "pending"
                        else L("備份已核對。", "Backup verified.")))
                # A list refresh is separate from the committed receipt. Failed
                # refresh never re-labels the write as uncommitted or retries it.
                await load_results(keep_receipt=True)
            except Exception as error:
                status.set_text(explain(error))
            finally:
                busy = False
                enabled()
                if selected["status"] != "unmapped":
                    editor["save"].disable()
                    editor["review_button"].disable()
            await focus_status()

        async def bind_person(identity, *, preserve=False):
            nonlocal selected, review, command, busy, binding
            if busy:
                return
            busy = True
            enabled()
            try:
                current = await run.io_bound(lambda: portal._setup_actions().collection_person(collection_mode, identity)
                    if collection_mode else portal.setup_person(identity))
                if not editor:
                    with editor_slot:
                        ui.separator()
                        editor["name"] = ui.label().classes("text-lg font-semibold").props("role=heading aria-level=2 data-testid=setup-selected")
                        editor["state"] = ui.label().props("role=status data-testid=setup-mapping-state").style("overflow-wrap:anywhere")
                        editor["email"] = ui.input(L("授權信箱（必填）", "Authorized mailbox (required)"), on_change=lambda _: changed()).classes("w-full").props(
                            "type=email autocomplete=off autocapitalize=off spellcheck=false maxlength=254 data-testid=setup-email").style("font-size:16px")
                        editor["refresh"] = ui.button(L("刷新名冊版本（保留輸入）", "Refresh directory version (keep input)"),
                            on_click=lambda: bind_person(selected["id"], preserve=True)).props("flat data-testid=setup-refresh")
                        editor["review_button"] = ui.button(L("核對映射", "Review mapping"), on_click=prepare).props("outline data-testid=setup-review")
                        editor["preview"] = ui.column().classes("w-full gap-2").props("data-testid=setup-preview")
                        editor["consent"] = ui.checkbox(L("我已核對此人與信箱，明確授權建立首次映射", "I reviewed this person and mailbox and authorize their first binding"),
                            value=False, on_change=lambda _: enabled()).classes("min-h-11").props("data-testid=setup-consent")
                        editor["save"] = ui.button(L("確認保存映射", "Confirm mailbox mapping"), on_click=save).props("data-testid=setup-save")
                binding = True
                selected, review, command = current, None, None
                editor["name"].set_text(f"{current['name']} · {current['form']} · {current['className']}")
                if not preserve:
                    editor["email"].set_value(current["email"] or "")
                editor["preview"].clear()
                editor["consent"].set_value(False)
                editor["state"].set_text(L("尚未設定信箱。", "No mailbox configured.") if current["status"] == "unmapped" else
                    L("已設定信箱：", "Configured mailbox: ") + (current["email"] or '—') + " · " + {
                        "mailbox_saved": L("本人尚未啟用", "Owner has not activated"),
                        "active": L("成員帳戶已啟用", "Member account active"),
                        "unavailable": L("帳戶不可用，需受控處理", "Account unavailable; controlled resolution required")}[current["status"]])
                status.set_text(L("輸入只保留於本頁；尚未保存。", "Input stays on this page; not yet saved.") if current["status"] == "unmapped" else
                    L("已設定的信箱只供核對；此頁不提供重綁或權限更改。", "Configured mailboxes are read-only here; no rebinding or authority changes."))
            except Exception as error:
                status.set_text(explain(error))
            finally:
                binding, busy = False, False
                enabled()
            if selected and selected["status"] == "unmapped":
                editor["email"].run_method("focus")
            else:
                await focus_status()

        async def choose(identity):
            nonlocal switching
            if busy or switching:
                return
            if selected is not None and identity == selected["id"]:
                return
            if dirty():
                switching = True
                with ui.dialog().props("role=alertdialog") as dialog, ui.card().classes("w-full max-w-md"):
                    ui.label(L("本頁信箱尚未保存。放棄輸入並選取另一人？", "This mailbox input is unsaved. Discard it and select another person?"))
                    ui.button(L("保留輸入", "Keep input"), on_click=lambda: dialog.submit(False)).props("outline")
                    ui.button(L("放棄並切換", "Discard and switch"), on_click=lambda: dialog.submit(True))
                try:
                    discard = await dialog
                finally:
                    dialog.delete()
                    switching = False
                if discard is not True:
                    return
            await bind_person(identity)

        def directory_page(term, page, collection, state):
            if collection:
                return portal._setup_actions().collection_directory(collection, query=term, page=page)
            return portal.setup_directory(query=term, page=page, state=state)

        async def load_results(*, keep_receipt=False):
            nonlocal data, query_generation, page_number
            query_generation += 1
            generation = query_generation
            query, page, state = search.value or "", page_number, filters.value
            try:
                incoming = await run.io_bound(directory_page, query, page, collection_mode, state)
                if generation != query_generation:
                    return
                data = incoming
                render_results()
            except Exception:
                if generation != query_generation:
                    return
                page_number = data["page"]
                if not keep_receipt:
                    status.set_text(L("未能更新列表；現有輸入保留，可重試搜尋。", "Could not refresh the list; input retained. Retry search."))

        async def search_now():
            nonlocal page_number
            clear_suggestions()
            page_number = 1
            await load_results()

        async def turn(delta):
            nonlocal page_number
            page_number = max(1, page_number+delta)
            await load_results()

        def switch_language():
            if dirty():
                status.set_text(L("請先保存映射，再切換語言；輸入仍保留。", "Save the mapping before changing language; input retained."))
                return
            toggle_locale()
            ui.navigate.reload()

        language = ui.button(L("English", "中文"), on_click=switch_language).props("flat data-testid=setup-language")

        async def choose_collection(event):
            nonlocal collection_mode, selected, review, command, page_number, switching
            proposed = event.value or ''
            if proposed == collection_mode or switching:
                return
            if busy:
                collection_choice.set_value(collection_mode)
                return
            switching = True
            try:
                if dirty():
                    with ui.dialog().props('role=alertdialog') as dialog, ui.card():
                        ui.label(L('放棄未保存的信箱輸入並切換名冊？', 'Discard unsaved mailbox input and change directory?'))
                        ui.button(L('保留輸入', 'Keep input'), on_click=lambda: dialog.submit(False))
                        ui.button(L('放棄並切換', 'Discard and switch'), on_click=lambda: dialog.submit(True))
                    try:
                        discard = await dialog
                    finally:
                        dialog.delete()
                    if discard is not True:
                        collection_choice.set_value(collection_mode)
                        return
                clear_suggestions()
                collection_mode = proposed
                selected = review = command = None
                editor_slot.clear()
                editor.clear()
                page_number = 1
                search.set_value('')
                search.props(f'maxlength={100 if collection_mode else 120}')
                await load_results()
            finally:
                switching = False

        def collection_labels():
            labels = {'': L('目前名冊', 'Current directory')}
            labels.update({r['collectionId']: f"{r['yearStart']}/{r['yearStart']+1}" for r in collection_options['items']})
            if collection_mode and collection_mode not in labels:
                labels[collection_mode] = L('已選問卷', 'Selected collection')
            return labels

        async def turn_collections(delta):
            nonlocal collection_options, collection_page
            if busy:
                return
            target = max(1, collection_page + delta)
            try:
                result = await run.io_bound(lambda: portal._setup_actions().collection_options(page=target))
                collection_options, collection_page = result, target
                collection_choice.set_options(collection_labels(), value=collection_mode)
                enabled()
            except Exception:
                status.set_text(L('未能更新問卷列表，請重試。', 'Could not refresh collections. Please retry.'))

        collection_choice = ui.select(collection_labels(), value='', label=L('設定範圍', 'Setup directory'),
            on_change=choose_collection).classes('w-full').props('data-testid=setup-collection')
        with ui.row():
            collection_previous = ui.button(L('上一頁問卷', 'Previous collections'), on_click=lambda: turn_collections(-1)).props('flat')
            collection_next = ui.button(L('下一頁問卷', 'Next collections'), on_click=lambda: turn_collections(1)).props('flat')
        with ui.row().classes("w-full items-end gap-2"):
            search = ui.input(L("搜尋姓名或班別", "Search name or class")).classes("grow min-w-0").props("maxlength=120 data-testid=setup-search").style("font-size:16px")
            search.on("keydown.enter", search_now)
            search_button = ui.button(L("搜尋", "Search"), on_click=search_now).props("outline data-testid=setup-search-submit")
        filters = ui.toggle({"unmapped": L("待設定", "Unmapped"), "mapped": L("已設定", "Mapped"), "all": L("全部", "All")},
            value="unmapped", on_change=search_now).props("no-caps unelevated data-testid=setup-filter")
        clear_suggestions = attach_suggestions(search,
            lambda term, scope: [row["name"] for row in directory_page(term, 1, *scope)["items"]],
            active=lambda: not search.is_deleted and not busy and not switching,
            scope=lambda: (collection_mode, filters.value))
        summary = ui.label().props("role=status data-testid=setup-list-summary")
        results = ui.column().classes("w-full gap-0")
        with ui.row().classes("w-full justify-between"):
            previous = ui.button(L("上一頁", "Previous"), on_click=lambda: turn(-1)).props("outline data-testid=setup-previous")
            following = ui.button(L("下一頁", "Next"), on_click=lambda: turn(1)).props("outline data-testid=setup-next")

        def render_results():
            results.clear()
            row_buttons.clear()
            summary.set_text(L(f"第 {data['page']} 頁 · 共 {data['total']} 人", f"Page {data['page']} · {data['total']} people"))
            with results:
                if not data["items"]:
                    ui.label(L("沒有符合的人員。可更改搜尋或先整理正式名冊。", "No matching people. Change the search or prepare the official directory."))
                for item in data["items"]:
                    with ui.row().classes("w-full items-center justify-between border-b py-3 gap-2").props("data-testid=setup-person"):
                        with ui.column().classes("gap-1 grow min-w-0"):
                            ui.label(item["name"]).classes("font-semibold").style("overflow-wrap:anywhere")
                            ui.label(f"{item['form']} · {item['className']} · " + (L("已設定", "Mapped") if item["mapped"] else L("待設定", "Unmapped")))
                        row_buttons.append(ui.button(L("選取", "Select"), on_click=lambda _, identity=item["id"]: choose(identity)).props("outline").classes("min-h-11"))
            enabled()
        render_results()
