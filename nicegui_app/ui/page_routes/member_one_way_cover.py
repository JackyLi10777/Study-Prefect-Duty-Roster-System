"""Exact one-way cover form; all mutations use MemberMutation recovery."""
from uuid import uuid4
from nicegui_app.ui.search_suggestions import attach_loaded_suggestions
from nicegui_app.ui.collaboration_policy_labels import missing_policy_settings
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.person_labels import person_label
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui_app.ui.member_workflow_tour import unavailable_duty
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.i18n import t
from nicegui_app.ui.inbox_navigation import open_exchange_result
from nicegui_app.ui.member_exchange_workbench import recheck_request, review_problem, review_failure, request_chrome, has_cover_candidates, source_view, request_method_switch
from .member_availability import _pager
from .member_exchanges import proposal_view, status_label


@ui.page("/members/cover/new")
async def new_one_way_cover(publication: str = "", date: str = "", post: str = "", index: int = 0, version: int = 0):
    title = t("member_request_cover_without_return")
    with surface(title) as protected:
        receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=cover-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value.get("proposal", {}).get("kind")), test_id="cover", concise=True, retry_backup=True, receipt_feedback=True)
        request_chrome(protected, title)
        try:
            portal = get_member_portal()
            source = {"date": date, "post": post, "seatIndex": index}
            ready = await run.io_bound(portal.readiness)
            if ready['oneWayCover']:
                # Bind the source even when only a different method is configured.
                choices = await run.io_bound(lambda: portal.exchange_choices(publication, source, expected_version=version or None))
            else:
                choices = await run.io_bound(lambda: portal.one_way_cover_choices(publication, source))
            if not mutation.alive():
                return
        except PermissionError:
            mutation.deny()
            return
        except ValueError as error:
            if not mutation.alive():
                return
            unavailable_duty(L("請聯絡 Head 設定代崗，再從「我的當值」提出申請。", "Ask the Head to set up cover, then start from My duties.")
                if str(error).startswith("NOT_CONFIGURED:") else L("此當值目前不能提出單向代崗，請核對最新安排。", "One-way cover is not available for this duty; check the current arrangement."))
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
            request_method_switch(portal, mutation, 'oneWayCover', publication, source, lambda: choices['version'],
                                  method_fields, lambda: busy)
            if ready["oneWayCover"]:
                unavailable_duty(L("Head 尚需設定：", "Head setup required: ") + missing_policy_settings(ready["oneWayCover"]))
                return
            if not has_cover_candidates(choices):
                return
            ui.label(L("發出邀請前可先核對安排及回覆期限。",
                       "You can check the duty and reply deadline before inviting them."))
            search = ui.input(L("搜尋當日沒有當值的成員", "Search members without a duty that day")).props("clearable maxlength=100 data-testid=cover-search").classes("w-full")
            offer_names, clear_suggestions = attach_loaded_suggestions(search)
            selection = ReferenceSearchSelect(
                {item["id"]: person_label(item["name"], match_code=item.get("matchCode")) for item in choices["items"]},
                label=L("代崗成員（必選）", "Covering member (required)"), reference=None, with_input=False).classes("w-full").props("data-testid=cover-recipient")
            empty = unavailable_duty(L("找不到符合搜尋條件的風紀。請更改或清除搜尋字詞。", "No matching prefects. Change or clear your search."), alert=False)
            empty.set_visibility(False)
            candidates = ui.row().classes("w-full")
            reason = ui.textarea(L("原因（雙方及 Head 可見，必填）", "Reason (visible to both parties and Head; required)")).props("autogrow maxlength=1000 data-testid=cover-reason").classes("w-full")
            preview = ui.column().classes("w-full gap-2").props("data-testid=cover-preview")
            consent = ui.checkbox(L("我同意由對方代崗，這次毋須補當值", "I consent to this one-way cover; no return duty is arranged"), value=False).classes("min-h-11").props("data-testid=cover-consent")
            consent.set_visibility(False)
        pending, generation = None, 0
        proposal_revision = 0
        controls = [selection, reason, consent, search]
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
            button.set_text(L("核對代崗安排", "Review cover"))
            update_action()

        async def load_candidates(page=1):
            nonlocal generation
            if busy or not button.visible or mutation.blocked():
                clear_suggestions()
                return
            generation += 1
            turn, term = generation, search.value or ""
            try:
                data = await run.io_bound(portal.one_way_cover_choices, publication, source, query=term, page=page)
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
                if not selection.value:
                    review_problem(mutation, L("請選擇代崗成員。", "Choose a Study Prefect to cover your duty.") if (reason.value or "").strip() else
                        L("請選擇代崗成員並填寫原因。", "Choose the counterpart and provide a reason."))
                    return
                if not (reason.value or "").strip():
                    review_problem(mutation, L("請填寫原因。", "Enter a reason."))
                    return
                if pending is None:
                    revision = proposal_revision
                    result = await run.io_bound(lambda: portal.preview_one_way_cover(publication, source, selection.value, expected_version=choices["version"]))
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
                await mutation.submit(portal.submit_one_way_cover, (publication, source, selection.value), dict(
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
            button = ui.button(L("核對代崗安排", "Review cover"), on_click=save).classes("min-h-11").props("data-testid=cover-submit")
        for control in (selection, reason):
            control.on_value_change(lambda _: invalidate())
        consent.on_value_change(lambda _: update_action())
        update_action()
        search.on_value_change(lambda _: load_candidates())
        with candidates:
            _pager(choices, load_candidates, prefix="cover-people")
