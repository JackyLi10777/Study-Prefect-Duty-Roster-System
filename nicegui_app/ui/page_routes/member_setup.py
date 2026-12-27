"""Local first-binding UI; no mailbox ownership or Head approval is fabricated."""
from uuid import uuid4

from nicegui import run, ui

from nicegui_app.member_identity import SchoolLoginEmailError
from nicegui_app.runtime import get_member_portal
from nicegui_app.services.command_outcome import failure_outcome
from nicegui_app.services.member_setup import MemberMappingError
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.backup_presentation import backup_label
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.i18n import role_label, toggle_locale
from nicegui_app.ui.member_surface import L, surface


def _membership_line(person):
    parts = [person["form"], person["className"]]
    if "roleCode" in person:
        parts.append(role_label(person["roleCode"]))
    if "yearStart" in person:
        year = person["yearStart"]
        parts.append(f"{year}/{year + 1}")
    return " · ".join(parts)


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
        with ui.row().classes("w-full justify-between items-center gap-2") as navigation:
            ui.link(L("返回存取控制台", "Back to access control"), "/access-control").classes("min-h-11 inline-flex items-center")
        ui.label(L("首次設定後，風紀須自行登入及啟用帳戶。儲存電郵不會寄信或更改權限。",
            "Each prefect signs in to activate their account. Saving an address sends no email and leaves access unchanged."))
        editor_slot = ui.column().classes("w-full gap-3")
        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=setup-status").style("overflow-wrap:anywhere")
        action_slot = ui.column().classes("w-full gap-3")
        action_slot.set_visibility(False)
        selected, review, command = None, None, None
        checking_email = None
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
            if busy or binding or checking_email:
                return
            review, command = None, None
            editor["preview"].clear()
            editor["consent"].set_value(False)
            status.set_text(L("電郵尚未儲存，請重新核對。", "Email not saved. Check the address again."))
            enabled()

        def enabled():
            for control in (search, search_button, filters, previous, following, language,
                            collection_choice, collection_previous, collection_next, *row_buttons):
                control.set_enabled(not busy)
            collection_choice.set_visibility(bool(collection_options["total"] or collection_mode))
            collection_pages.set_visibility(collection_page > 1 or collection_options["total"] > 20)
            collection_previous.set_enabled(not busy and collection_page > 1)
            collection_next.set_enabled(not busy and collection_page * 20 < collection_options['total'])
            directory_pages.set_visibility(page_number > 1 or data["total"] > 20)
            previous.set_enabled(not busy and page_number > 1)
            following.set_enabled(not busy and page_number*20 < data["total"])
            if not editor:
                return
            unbound = selected is not None and selected["status"] == "unmapped"
            editable = unbound and not checking_email
            editor["email"].set_enabled(not busy and editable)
            editor["email"].set_visibility(editable)
            editor["review_button"].set_visibility(editable)
            editor["save"].set_visibility(editable)
            editor["refresh"].set_visibility(unbound or bool(selected and selected.get("bindingBackup")))
            editor["refresh"].set_text(L("重新查核", "Check again") if checking_email or not unbound else
                                       L("重新載入名冊", "Reload directory"))
            editor["review_button"].set_enabled(not busy and editable and bool((editor["email"].value or "").strip()))
            editor["consent"].set_visibility(unbound and review is not None)
            editor["consent"].set_enabled(not busy and review is not None)
            editor["save"].set_enabled(not busy and editable and review is not None and editor["consent"].value is True)
            editor["refresh"].set_enabled(not busy and selected is not None)

        def dirty():
            return selected is not None and selected["status"] == "unmapped" and bool((editor["email"].value or "").strip())

        def explain(error):
            if isinstance(error, SchoolLoginEmailError):
                return L("請核對校內電郵地址，結尾應為 @syss.edu.hk 或 @singyin.edu.hk。",
                         "Check the school email address. It should end in @syss.edu.hk or @singyin.edu.hk.")
            if isinstance(error, MemberMappingError):
                return L("此電郵已用於其他帳戶，請核對風紀及電郵地址。", "This email address is already in use. Check the prefect and address.")
            if isinstance(error, WorkflowConflictError):
                return L("名冊或電郵設定有變，請重新載入名冊再核對。", "The directory or email setting has changed. Reload the directory and check again.")
            if isinstance(error, ValueError):
                return L("請先輸入有效的電郵地址，再核對及確認。", "Enter a valid email address, then review and confirm.")
            return L("未能確認是否已儲存。請先核對名冊，原有輸入已保留。", "Save unconfirmed. Check the directory first. Your entry is still here.")

        async def prepare():
            nonlocal review, command, busy
            if busy or checking_email or selected is None or selected["status"] != "unmapped":
                return
            busy = True
            fix_address = False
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
                    ui.label(L("待確認", "Awaiting confirmation")).classes("font-semibold")
                    ui.label(result["name"]).style("overflow-wrap:anywhere")
                    ui.label(_membership_line(result))
                    ui.label(result["email"]).style("overflow-wrap:anywhere").props("data-testid=setup-reviewed-email")
                status.set_text(L("尚未儲存。", "Not saved."))
            except Exception as error:
                fix_address = isinstance(error, (ValueError, MemberMappingError))
                status.set_text(explain(error))
            finally:
                busy = False
                enabled()
            if fix_address:
                with client:
                    await ui.run_javascript("""(() => {
                        const input = document.querySelector('[data-testid=setup-email]');
                        if (input) {
                            input.focus();
                            input.scrollLeft = input.scrollWidth;
                        }
                    })()""")
            else:
                await focus_status()

        async def submit_binding():
            if collection_mode:
                return await run.io_bound(lambda: portal._setup_actions().save_collection_email(
                    collection_mode, selected['id'], editor['email'].value,
                    expected_person_version=selected['personVersion'], expected_membership_version=selected['membershipVersion'],
                    preview_fingerprint=review['fingerprint'], confirmed=editor['consent'].value is True, command_id=command))
            return await run.io_bound(lambda: portal.save_member_email(selected["id"], editor["email"].value,
                    expected_version=selected["version"], preview_fingerprint=review["fingerprint"],
                    confirmed=editor["consent"].value is True, command_id=command))

        def binding_status(person):
            backup = person.get("bindingBackup")
            if backup is None:
                return L("已設定的電郵只供核對。", "Existing email addresses are read-only.")
            label = backup_label(backup, L("備份已核實", "Backup verified"),
                                 L("備份待修復，請先處理備份", "Backup pending. Repair the backup first"))
            return L("電郵已儲存。", "Email saved. ") + label + L("。", ".")

        async def save():
            nonlocal busy, selected, review, command, checking_email, query_generation
            if busy or checking_email or review is None or editor["consent"].value is not True:
                return
            busy = True
            enabled()
            try:
                try:
                    result = await submit_binding()
                except Exception as error:
                    outcome = failure_outcome(error)
                    if outcome.evidence == "committed":
                        result = outcome.receipt
                    elif outcome.evidence == "unknown":
                        checking_email = review["email"]
                        editor["state"].set_text(checking_email)
                        status.set_text(L("正在查核電郵…", "Checking the saved address…"))
                    else:
                        status.set_text(explain(error))
                        await focus_status()
                        return
                editor["preview"].clear()
                editor["consent"].set_value(False)
                # An older list must not describe a submitted address as still missing.
                query_generation += 1
                for row in data["items"]:
                    if row["id"] == selected["id"]:
                        row["mapped"] = None if checking_email else True
                render_results()
                if not checking_email:
                    selected = {**selected, "email": review["email"], "status": "mailbox_saved", "bindingBackup": result}
                    editor["state"].set_text(selected["email"] + " · " + L("本人尚未啟用", "Owner has not activated"))
                    status.set_text(binding_status(selected))
                    enabled()
                    await load_results(keep_receipt=True)
                review = command = None
            finally:
                busy = False
                enabled()
            if checking_email:
                await bind_person(selected["id"], preserve=True)
            else:
                await focus_status()

        async def bind_person(identity, *, preserve=False):
            nonlocal selected, review, command, busy, binding, checking_email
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
                        editor["membership"] = ui.label().props("data-testid=setup-membership")
                        editor["state"] = ui.label().props("role=status data-testid=setup-mapping-state").style("overflow-wrap:anywhere")
                        editor["email"] = ui.input(L("電郵地址（必填）", "Email address (required)"), on_change=lambda _: changed()).classes("w-full").props(
                            "type=email autocomplete=off autocapitalize=off spellcheck=false maxlength=254 data-testid=setup-email").style("font-size:16px")
                    action_slot.set_visibility(True)
                    with action_slot:
                        with ui.row().classes("w-full items-center gap-2"):
                            editor["review_button"] = ui.button(L("核對電郵", "Check email"), on_click=prepare).props("outline data-testid=setup-review")
                            editor["refresh"] = ui.button(L("重新載入名冊", "Reload directory"),
                                on_click=lambda: bind_person(selected["id"], preserve=True)).props("flat data-testid=setup-refresh")
                        editor["preview"] = ui.column().classes("w-full gap-2").props("data-testid=setup-preview")
                        editor["consent"] = ui.checkbox(L("我已核對姓名及電郵，同意為這位風紀設定此地址", "I have checked the name and email and authorise this address for the prefect"),
                            value=False, on_change=lambda _: enabled()).classes("min-h-11").props("data-testid=setup-consent")
                        editor["save"] = ui.button(L("確認儲存", "Confirm and save"), on_click=save).props("data-testid=setup-save")
                binding = True
                if not preserve:
                    checking_email = None
                selected, review, command = current, None, None
                editor["name"].set_text(current["name"])
                editor["membership"].set_text(_membership_line(current))
                if not preserve or current["status"] != "unmapped":
                    editor["email"].set_value(current["email"] or "")
                editor["preview"].clear()
                editor["consent"].set_value(False)
                editor["state"].set_text(L("尚未設定電郵。", "No email address yet.") if current["status"] == "unmapped" else
                    (current["email"] or '—') + " · " + {
                        "mailbox_saved": L("本人尚未啟用", "Owner has not activated"),
                        "active": L("成員帳戶已啟用", "Member account active"),
                        "unavailable": L("帳戶不可用，需受控處理", "Account unavailable; controlled resolution required")}[current["status"]])
                if current["status"] == "unmapped":
                    status.set_text(L("尚未儲存。請核對電郵。", "Not saved. Check the address.") if checking_email else
                                    L("尚未儲存。", "Not saved."))
                elif checking_email and current["email"] != checking_email:
                    status.set_text(L("名冊已記錄另一個電郵，請核對上方的地址。",
                                      "A different address is on file. Check the address above."))
                else:
                    status.set_text(binding_status(current))
                checking_email = None
                if preserve:
                    await load_results(keep_receipt=True)
            except Exception:
                status.set_text(L("暫時未能查核電郵，毋須再次儲存。",
                                  "Could not check the address. No need to save it again.") if checking_email else
                                L("未能載入這位成員的資料，請再試。", "Could not load this member. Try again."))
            finally:
                binding, busy = False, False
                enabled()
            if selected and selected["status"] == "unmapped" and not checking_email:
                editor["email"].run_method("focus")
            else:
                await focus_status()

        async def choose(identity):
            nonlocal switching
            if busy or switching:
                return
            if selected is not None and identity == selected["id"]:
                if checking_email or selected["status"] != "unmapped":
                    await bind_person(identity, preserve=True)
                return
            if dirty():
                switching = True
                with ui.dialog().props("role=alertdialog") as dialog, ui.card().classes("w-full max-w-md"):
                    ui.label(L("放棄電郵輸入並選取另一人？", "Discard this address and select another person?"))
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
                return portal._setup_actions().collection_directory(collection, query=term, page=page, state=state)
            return portal.setup_directory(query=term, page=page, state=state)

        async def load_results(*, keep_receipt=False):
            nonlocal data, query_generation, page_number
            query_generation += 1
            generation = query_generation
            query, page, state, collection = search.value or "", page_number, filters.value, collection_mode
            try:
                incoming = await run.io_bound(directory_page, query, page, collection, state)
                if generation != query_generation:
                    return
                # Saving the last unmapped address can remove the current page.
                last = max(1, (incoming["total"] + 19) // 20)
                if page > last:
                    incoming = (await run.io_bound(directory_page, query, last, collection, state)
                                if incoming["total"] else {**incoming, "page": 1})
                    if generation != query_generation:
                        return
                page_number = incoming["page"]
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
                status.set_text(L("已保留輸入的電郵。請先儲存或清空電郵，再切換語言。", "Save or clear the address before switching language. Your entry is still here."))
                return
            toggle_locale()
            ui.navigate.reload()

        with navigation:
            language = ui.button(L("English", "中文"), on_click=switch_language).props("flat data-testid=setup-language")

        async def choose_collection(event):
            nonlocal collection_mode, selected, review, command, page_number, switching, checking_email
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
                        ui.label(L('放棄電郵輸入並切換名冊？', 'Discard this address and change directory?'))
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
                selected = review = command = checking_email = None
                editor_slot.clear()
                action_slot.clear()
                action_slot.set_visibility(False)
                status.set_text('')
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
        with ui.row() as collection_pages:
            collection_previous = ui.button(L('上一頁問卷', 'Previous collections'), on_click=lambda: turn_collections(-1)).props('flat')
            collection_next = ui.button(L('下一頁問卷', 'Next collections'), on_click=lambda: turn_collections(1)).props('flat')
        with ui.row().classes("w-full items-end gap-2"):
            search = ui.input(L("搜尋姓名或班別", "Search name or class")).classes("grow min-w-0").props("maxlength=120 data-testid=setup-search").style("font-size:16px")
            search_button = ui.button(L("搜尋", "Search"), on_click=search_now).props("outline data-testid=setup-search-submit")
        filters = ui.toggle({"unmapped": L("待設定", "Unmapped"), "mapped": L("已設定", "Mapped"), "all": L("全部", "All")},
            value="unmapped", on_change=search_now).props("no-caps unelevated data-testid=setup-filter")
        clear_suggestions = attach_suggestions(search,
            lambda term, scope: [row["name"] for row in directory_page(term, 1, *scope)["items"]],
            submit=search_now, active=lambda: not search.is_deleted and not busy and not switching,
            scope=lambda: (collection_mode, filters.value))
        summary = ui.label().props("role=status data-testid=setup-list-summary")
        results = ui.column().classes("w-full gap-0")
        with ui.row().classes("w-full justify-between") as directory_pages:
            previous = ui.button(L("上一頁", "Previous"), on_click=lambda: turn(-1)).props("outline data-testid=setup-previous")
            following = ui.button(L("下一頁", "Next"), on_click=lambda: turn(1)).props("outline data-testid=setup-next")

        def render_results():
            results.clear()
            row_buttons.clear()
            total = data["total"]
            summary.set_visibility(total > 0)
            if total > 20:
                summary.set_text(L(f"第 {data['page']} 頁 · 共 {total} 人", f"Page {data['page']} · {total} people"))
            elif total:
                summary.set_text(L(f"共 {total} 人", "1 person" if total == 1 else f"{total} people"))
            with results:
                if not data["items"]:
                    if search.value:
                        ui.label(L("找不到相符的風紀。請核對姓名或班別。", "No matches. Check the name or class."))
                    elif filters.value == "unmapped":
                        ui.label(L("目前沒有待設定電郵的風紀。", "No prefects are waiting for an email address."))
                    else:
                        ui.label(L("這份名單暫時未有紀錄。", "No records in this list yet."))
                for item in data["items"]:
                    with ui.row().classes("w-full items-center justify-between border-b py-3 gap-2").props("data-testid=setup-person"):
                        with ui.column().classes("gap-1 grow min-w-0"):
                            ui.label(item["name"]).classes("font-semibold").style("overflow-wrap:anywhere")
                            mapping = L("已設定", "Mapped") if item["mapped"] else L("待設定", "Unmapped")
                            if item["mapped"] is None:
                                mapping = L("待查核", "Unconfirmed")
                            ui.label(_membership_line(item) + " · " + mapping)
                        row_buttons.append(ui.button(L("選取", "Select"), on_click=lambda _, identity=item["id"]: choose(identity)).props("outline").classes("min-h-11"))
            enabled()
        render_results()
