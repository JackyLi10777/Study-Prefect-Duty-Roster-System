"""School-year participation without creating another identity or account."""
from roster_core.command_backup_policy import receipt_backup_valid
from copy import deepcopy
from datetime import date, timedelta
from nicegui_app.ui.date_display import date_range_text
from uuid import UUID, uuid4
from nicegui import ui, run
from nicegui_app.ui.workflow_navigation import ChoicePager
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.member_surface import L, surface, has_study_work_access
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.components import dialog
from nicegui_app.ui.person_labels import head_overlap_notice, person_label
from nicegui_app.ui.i18n import role_label
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui_app.ui.page_shared import _delete_dialog_after_close


def _person_label(row):
    return person_label(row["name"], row.get("className", ""), match_code=row.get("matchCode"))


def _person_options(rows):
    return {identity: _person_label(row) for identity, row in rows.items()}


def blocker_label(code):
    return {
        "merged_person_requires_correction": L("此身份已合併，請先核對身份更正。", "This identity is merged; resolve the correction first."),
        "membership_year_already_exists": L("該學年已有隊籍，不能重複建立。", "A membership already exists for that school year."),
        "membership_dates_overlap": L("隊籍日期重疊，請修正日期。", "Membership dates overlap; correct the dates."),
        "head_membership_requires_system_administrator": L("請由現任 Head 處理新任 Head 的隊籍。", "A current Head must confirm the new Head’s membership."),
        "assist_weekday_already_owned": L("該學年的 Assist. in charge 固定星期已有負責人。", "That year's fixed Assist. in charge weekday already has an owner."),
        "confirmed_availability_required": L("未找到可沿用的已確認可當值日。請核對成員資料後另行確認。", "No confirmed recurring availability was found. Review the member's information before confirming new values."),
    }.get(code, code)


def _enrolment_receipt_matches(result, attempt):
    review, payload = attempt['expected']['review'], attempt['kwargs']
    # The command freezes the resolved authority projection. Directory-profile
    # selection updates a different mapped membership row, not this receipt.
    actor = review['actorEvidence']
    if not (type(result) is dict and result.get('commandId') == payload['command_id']
            and result.get('personId') == attempt['args'][0] == review['personId']
            and type(result.get('version')) is int and result['version'] == payload['expected_version'] + 1
            and result.get('yearStart') == payload['values']['yearStart']
            and type(result.get('yearStart')) is int and result.get('status') == 'enrolled'
            and result.get('accountsAndDutiesUnchanged') is True
            and result.get('actorEvidence') == actor
            and type(result.get('replayed')) is bool and receipt_backup_valid(result)
            and type(result.get('membershipId')) is str):
        return False
    try:
        return str(UUID(result['membershipId'])) == result['membershipId']
    except ValueError:
        return False


@ui.page("/members/head/memberships")
async def membership_page(person_id: str = '', membership_id: str = ''):
    with surface(L("新學年隊籍", "New school-year membership")) as protected:
        from nicegui_app.ui.head_settings_workbench import membership_chrome, MembershipDesk
        roles = {}
        try:
            portal = get_member_portal()
            service = portal.memberships()
            first_page = await run.io_bound(service.people, with_page=True)
            initial = first_page["items"]
            roles = await run.io_bound(portal.help_context)
        except Exception:
            if protected.is_deleted:
                return
            membership_chrome(protected, roles=roles)
            ui.label(L("只有現任 Head 可管理隊籍。", "Only a current Head can manage memberships.")).props("role=alert data-testid=membership-denied")
            return
        if protected.is_deleted:
            return
        membership_chrome(protected, roles=roles)
        ui.label(L("可選擇是否沿用已確認的恆常可當值日。帳戶、過往隊籍及已發布當值不變。",
            "Choose whether to carry forward confirmed recurring availability. Accounts, past memberships and published duties stay unchanged."))
        from nicegui_app.ui.member_profile_settings import SettingEditor
        from roster_core.member_profile_settings import CLASSIFICATION_OPERATION
        classification_service = portal.profile_settings()
        desk = MembershipDesk()
        classification_root = ui.column().classes('w-full').props('data-testid=membership-classification-section')
        classification_editor, classification_generation = [None], [0]
        classification_selector = [None]
        state = {"people": {row["id"]: row for row in initial}, "generation": 0,
            "searchGeneration": 0, "review": None, "command": None, "busy": False,
            "selectedPerson": None, "selectedMembership": None, "classificationSwitching": False, "classificationLoading": False, "personGeneration": 0}
        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=membership-status").style("overflow-wrap:anywhere")
        def dispose_children():
            state['generation'] += 1
            state['personGeneration'] = state.get('personGeneration', 0) + 1
            state['searchGeneration'] += 1
            classification_generation[0] += 1
            if classification_editor[0] is not None:
                classification_editor[0].dispose()
        mutation = MemberMutation(protected, status,
            describe=lambda r: L('隊籍已建立，通知已記錄', 'Membership created; notification recorded') + f" · {r['yearStart']}",
            validator=_enrolment_receipt_matches, test_id='membership', on_terminal=dispose_children)
        def classification_busy():
            editor = classification_editor[0]
            return bool(editor and (editor.busy or editor.attempt and editor.attempt.outcome in {'unknown', 'in_flight'}))

        def restore_classification_scope():
            editor = classification_editor[0]
            identity = state.get('selectedPerson')
            if identity is None and editor is not None:
                identity = editor.snapshot['scope']['personId']
            if person.value != identity:
                person.set_value(identity)
            selector = classification_selector[0]
            if selector is not None and not selector.is_deleted and selector.value != state.get('selectedMembership'):
                selector.set_value(state.get('selectedMembership'))

        async def confirm_classification_switch():
            editor = classification_editor[0]
            if state.get('classificationSwitching'):
                restore_classification_scope()
                return False
            if classification_busy() or mutation.busy or mutation.unresolved():
                restore_classification_scope()
                if editor is not None:
                    editor.status.set_text(L('先處理原分類指令，再更換人員或隊籍。',
                        'Resolve the original classification command before changing person or membership.'))
                return False
            if editor is None:
                return True
            restore_classification_scope()
            state['classificationSwitching'] = True
            generation, editor_generation = classification_generation[0], editor.generation
            try:
                dirty = await editor.pending_changes()
                if (not mutation.alive() or classification_editor[0] is not editor
                        or generation != classification_generation[0] or editor_generation != editor.generation
                        or classification_busy() or mutation.busy or mutation.unresolved()):
                    return False
                if dirty is None:
                    editor.status.set_text(L('請先完成輸入法文字或目前操作；分類輸入仍保留。',
                        'Finish composing text or the current operation first. Classification input is retained.'))
                    return False
                if not dirty:
                    return True
                with ui.element('div').classes('hidden') as dialog_owner, dialog(
                        title=L('放棄未儲存的分類調整？', 'Discard unsaved classification changes?'),
                        description=L('只放棄目前分類的選擇、原因及未提交核對；右方新學年隊籍表單保持不變。',
                            'Discard only this classification choice, reason and unsubmitted review. The new-year enrolment form stays unchanged.'),
                        presentation='alert', test_id='classification-discard-confirm') as modal:
                    ui.button(L('保留並返回', 'Keep editing'), on_click=lambda: modal.submit(False)).props('flat data-testid=classification-keep-editing')
                    ui.button(L('放棄並切換', 'Discard and switch'), on_click=lambda: modal.submit(True)).props('data-testid=classification-discard-switch')
                _delete_dialog_after_close(modal, lifetime_owner=dialog_owner)
                confirmed = await modal
                return bool(confirmed and mutation.alive() and classification_editor[0] is editor
                    and generation == classification_generation[0] and editor_generation == editor.generation
                    and not classification_busy() and not mutation.busy and not mutation.unresolved())
            finally:
                state['classificationSwitching'] = False

        async def show_classification(identifier):
            if not mutation.alive() or classification_root.is_deleted:
                return
            if identifier == state.get('selectedMembership') and (classification_editor[0] is not None or state.get('classificationLoading')):
                return
            if not await confirm_classification_switch():
                return
            if not mutation.alive() or classification_root.is_deleted:
                return
            state['selectedMembership'] = identifier
            selector = classification_selector[0]
            if selector is not None and not selector.is_deleted and selector.value != identifier:
                selector.set_value(identifier)
            classification_generation[0] += 1
            current_generation = classification_generation[0]
            identity = person.value
            if classification_editor[0]:
                classification_editor[0].dispose()
                classification_editor[0] = None
            classification_root.clear()
            if not identifier:
                return
            if not has_study_work_access(roles):
                with classification_root:
                    ui.label(L('請由現任 Head 調整分類。',
                        'Ask a current Head to change the classification.'))
                return
            state['classificationLoading'] = True
            try:
                current = await run.io_bound(classification_service.classification, identifier)
                if (not mutation.alive() or classification_root.is_deleted
                        or current_generation != classification_generation[0] or person.value != identity
                        or state.get('selectedMembership') != identifier):
                    return
                if current['scope']['personId'] != identity or current['scope']['membershipId'] != identifier:
                    raise ValueError('Person/membership identity does not match')
                with classification_root:
                    classification_editor[0] = SettingEditor(classification_service, CLASSIFICATION_OPERATION,
                        current, membership_id=identifier, owner=mutation)
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and current_generation == classification_generation[0]:
                    mutation.note(L('未能核對所選隊籍。', 'Could not verify the selected membership.'))
            finally:
                if current_generation == classification_generation[0]:
                    state['classificationLoading'] = False

        def changed():
            if not mutation.alive():
                return
            state.update(review=None, command=None)
            state["generation"] += 1
            confirmation.set_value(False)
            submit.disable()
            evidence.clear()
            if mutation.unresolved():
                mutation.note('')

        async def search(page=1):
            if not mutation.alive():
                return
            state['searchGeneration'] += 1
            generation, term = state['searchGeneration'], query.value or ''
            try:
                window = await run.io_bound(lambda: service.people(query=term, page=page, with_page=True))
                rows = window["items"]
                if not mutation.alive() or generation != state['searchGeneration'] or (query.value or '') != term:
                    return
                selected_rows = {key: row for key, row in state['people'].items() if key == person.value}
                for row in rows:
                    prior = selected_rows.get(row['id'])
                    if prior is None or row['version'] >= prior['version']:
                        selected_rows[row['id']] = row
                state['people'] = selected_rows
                person.set_options(_person_options(selected_rows))
                pager.show(page, window["hasNext"])
                pager.set_enabled(not mutation.busy and not mutation.pending_backup())
                if mutation.attempt and mutation.attempt['state'] == 'committed':
                    mutation.projection_loaded()
                return True
            except PermissionError:
                mutation.deny()
                return False
            except Exception:
                if mutation.alive() and generation == state['searchGeneration']:
                    mutation.note(L('搜尋失敗，輸入已保留。請重新搜尋以核對目前版本。',
                        'Search failed; input is retained. Search again to verify current versions.'))
                return False

        async def selected():
            if not mutation.alive():
                return
            identity = person.value
            if identity == state.get('selectedPerson'):
                return
            if not await confirm_classification_switch():
                return
            if not mutation.alive():
                return
            state.update(selectedPerson=identity, selectedMembership=None, classificationLoading=False,
                personGeneration=state.get('personGeneration', 0) + 1)
            if person.value != identity:
                person.set_value(identity)
            classification_generation[0] += 1
            if classification_editor[0]:
                classification_editor[0].dispose()
                classification_editor[0] = None
            classification_root.clear()
            changed()
            person_generation, identity = state["personGeneration"], person.value
            history.clear()
            classification_selector[0] = None
            if not person.value:
                return
            try:
                rows = await run.io_bound(lambda: service.profiles(identity))
                if not mutation.alive() or person_generation != state["personGeneration"] or person.value != identity:
                    return
                with history:
                    if rows:
                        ui.label(L('隊籍紀錄', 'Membership history')).classes('font-semibold').props(
                            'role=heading aria-level=2 data-testid=membership-history-heading')
                    for row in rows:
                        ui.label(f"{row['year_start']}–{row['year_start']+1} · {row['class_name']} · {row['starts_on']} → {row['ends_before']}")
                    async def membership_selected(event):
                        if (mutation.alive() and classification_selector[0] is selector
                                and not selector.is_deleted and person.value == identity):
                            await show_classification(event.value)
                    selector = ui.select({row['membership_id']: f"{row['year_start']}–{row['year_start']+1}" for row in rows},
                        label=L('調整既有隊籍分類', 'Classify existing membership'),
                        on_change=membership_selected).props('data-testid=classification-membership data-sy-browse-only').classes('w-full')
                    classification_selector[0] = selector
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and person_generation == state['personGeneration']:
                    mutation.note(L("未能讀取隊籍，請重試。", "Could not read memberships; retry."))

        def year_changed():
            if not mutation.alive():
                return
            changed()
            if year.value is not None and float(year.value).is_integer() and 1 <= int(year.value) <= 9998:
                start.set_value(f"{int(year.value)}-09-01")
                end.set_value(f"{int(year.value)+1}-09-01")

        def values():
            if year.value is None or not float(year.value).is_integer():
                raise ValueError("Select a whole school year.")
            return {"yearStart": int(year.value), "startsOn": start.value, "endsBefore": end.value,
                "form": form.value, "className": class_name.value, "roleCode": role.value,
                "availableDays": None if carry.value else list(days.value or []), "needsMentoring": mentoring.value,
                "fixedGeneralDuty": fixed.value, "selectDirectory": directory.value}

        async def preview():
            if mutation.blocked() or classification_busy() or state["busy"] or person.value not in state["people"]:
                return
            state["busy"] = True
            generation = state["generation"]
            try:
                identity = person.value
                option = state["people"][identity]
                version, proposed = option["version"], values()
                result = await run.io_bound(lambda: service.preview(identity, expected_version=version, values=proposed))
                if not mutation.alive() or generation != state["generation"]:
                    return
                if (result['personId'] != identity or result['personVersion'] != version
                        or result['values'] != proposed or type(result['systemAdministrator']) is not bool):
                    raise ValueError('The preview does not match the selected person and school-year profile')
                confirmation.set_value(False)
                state.update(review=result, command="membership:"+uuid4().hex)
                evidence.clear()
                with evidence:
                    person_text = _person_label({**option, "name": result["name"]})
                    new_class = proposed["className"]
                    if new_class != option.get("className"):
                        person_text += (" → " if option.get("className") else " · ") + new_class
                    ui.label(f"{person_text} · {role.options[proposed['roleCode']]}").classes("font-semibold").style(
                        "overflow-wrap:anywhere")
                    ui.label(date_range_text(proposed["startsOn"], date.fromisoformat(proposed["endsBefore"]) - timedelta(days=1)))
                    if result.get("headOverlaps"):
                        ui.label(head_overlap_notice(result["headOverlaps"])).classes("sy-head-term-note").props(
                            "role=status data-testid=membership-head-overlap")
                    source = result.get('recurringAvailabilitySource')
                    if source:
                        ui.label(L(f"沿用 {source['yearStart']}–{source['yearStart']+1} 已確認的恆常可當值日。",
                            f"Carry forward confirmed recurring availability from {source['yearStart']}–{source['yearStart']+1}."))
                    weekdays = L("、", ", ").join(day_names[day] for day in result["effectiveAvailableDays"])
                    ui.label(L("可當值日 · ", "Available · ") + weekdays if weekdays else
                             L("沒有恆常可當值日", "No recurring availability"))
                    ui.label(L("手動起始分為零，保留過往當值紀錄。", "Manual starting points are zero. Previous duty records are kept."))
                    if proposed["selectDirectory"]:
                        ui.label(L("名冊會顯示這學年的資料。", "The directory will show this year's profile."))
                    for code in result["blockers"]:
                        ui.label(blocker_label(code)).props("role=alert")
                status.set_text(L("已核對，尚未儲存。", "Reviewed; not saved."))
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and generation == state['generation']:
                    mutation.note(L("請檢查學年、日期及必要欄位；身份版本變更時重新搜尋。", "Check year, dates and required fields; search again if the person version changed."))
            finally:
                state["busy"] = False

        async def apply():
            review = state['review']
            if (mutation.blocked() or classification_busy() or state['busy'] or review is None
                    or review['blockers'] or not confirmation.value):
                return
            reason_text = reason.value or ''
            if type(reason_text) is not str or len(reason_text.strip()) > 1000:
                mutation.note(L('原因可選填，上限 1,000 字。', 'A reason is optional, with a maximum of 1000 characters.'))
                return
            captured, command = deepcopy(review), state['command']
            state['busy'] = True
            for control in controls:
                if not control.is_deleted:
                    control.disable()
            async def presented(_result):
                if not mutation.alive():
                    return
                if state['command'] == command:
                    state.update(review=None, command=None)
                    confirmation.set_value(False)
                    evidence.clear()
                # A receipt never overwrites a newer person projection, especially on replay.
                if not await search(pager.page):
                    if mutation.alive():
                        raise OSError('Current person projection could not refresh')
                    return
                if mutation.alive():
                    await ui.run_javascript("document.querySelector('[data-testid=membership-status]')?.focus()")
            try:
                await mutation.submit(service.enrol, (captured['personId'],), dict(
                    expected_version=captured['personVersion'], values=captured['values'],
                    fingerprint=captured['fingerprint'], confirmed=True, reason=reason_text,
                    command_id=command), expected={'kind': 'enrolment', 'review': captured},
                    after=presented, result_path=None)
                if (mutation.alive() and state['command'] == command and mutation.attempt
                        and mutation.attempt["state"] == "not_committed"):
                    changed()
            finally:
                state['busy'] = False
                mutation.controls(controls, submit=(submit,))
                if mutation.alive():
                    pager.set_enabled(not mutation.busy and not mutation.pending_backup())
                if mutation.alive() and carry.value and not days.is_deleted:
                    days.disable()
                if mutation.alive() and not submit.is_deleted:
                    submit.set_enabled(bool(not mutation.blocked() and state['review'] and confirmation.value))

        with ui.row().classes("sy-person-search w-full items-center gap-3") as lookup:
            query = ui.input(L("搜尋姓名", "Search names")).classes("w-full").props("data-sy-browse-only")
            search_button = ui.button(L("搜尋人員", "Search people"), on_click=lambda: search()).props("outline")
            attach_suggestions(query, lambda term: [row["name"] for row in service.people(query=term)],
                submit=search, active=lambda: mutation.alive() and not state["busy"] and not mutation.navigation_locked() and not classification_busy())
        pager = ChoicePager(search, first_page["hasNext"])
        person = ReferenceSearchSelect(_person_options(state["people"]), reference=None,
            label=L("現有人員", "Existing person")).classes("w-full").props("data-testid=membership-person data-sy-browse-only")
        history = ui.column().classes("w-full gap-1")
        year = ui.number(L("學年開始年份", "School year starts in"), min=1, max=9998, step=1, on_change=year_changed).classes("w-full").props("data-testid=membership-year")
        start = ui.input(L("隊籍開始日（包括）", "Membership starts (inclusive)"), on_change=changed).props("type=date").classes("w-full")
        end = ui.input(L("隊籍結束日（不包括）", "Membership ends (exclusive)"), on_change=changed).props("type=date").classes("w-full")
        form = ui.select(["F.3", "F.4", "F.5", "F.6"], label=L("年級", "Form"), on_change=changed).classes("w-full").props("data-testid=membership-form")
        class_name = ui.input(L("班別", "Class"), on_change=changed).classes("w-full").props("data-testid=membership-class")
        role = ui.select({code: role_label(code) for code in ("study_prefect", "assistant_head", "head")},
            label=L("本學年職務", "Role for this year"), on_change=changed).classes("w-full").props("data-testid=membership-role")
        day_names = {"MONDAY": L("星期一", "Monday"), "TUESDAY": L("星期二", "Tuesday"), "WEDNESDAY": L("星期三", "Wednesday"),
            "THURSDAY": L("星期四", "Thursday"), "FRIDAY": L("星期五", "Friday")}
        days = ui.select(day_names, multiple=True, label=L("恆常可當值日", "Recurring available weekdays"), on_change=changed).classes("w-full").props("data-testid=membership-days")
        def carry_changed():
            changed()
            days.set_enabled(not carry.value and not mutation.blocked())
        carry = ui.checkbox(L('沿用上一個學年已確認的恆常可當值日', 'Carry forward the last confirmed recurring availability'),
            value=True, on_change=carry_changed).props('data-testid=membership-carry-availability')
        days.disable()
        fixed = ui.select({"NONE": L("沒有固定星期", "No fixed weekday"), **day_names}, value="NONE", label=L("Assist. in charge 固定星期", "Fixed Assist. in charge weekday"), on_change=changed).classes("w-full")
        mentoring = ui.checkbox(L("需要師徒支援", "Needs mentoring support"), on_change=changed)
        directory = ui.checkbox(L("在名冊管理顯示本學年設定（不改變日期資格）", "Show this year's profile in directory management (eligibility stays date-based)"), on_change=changed)
        reason = ui.textarea(L("原因（選填）", "Reason (optional)")).classes("w-full").props("autogrow rows=2 maxlength=1000")
        preview_button = ui.button(L("核對隊籍", "Review membership"), on_click=preview).props("outline data-testid=membership-review")
        evidence = ui.column().classes("w-full gap-2")
        confirmation = ui.checkbox(L("我已確認身份、日期及新學年設定", "I confirm the person, dates and new-year profile"), on_change=lambda: submit.set_enabled(bool(not mutation.blocked() and state["review"] and not state["review"]["blockers"] and confirmation.value)) if mutation.alive() else None).props("data-testid=membership-confirm")
        submit = ui.button(L("建立隊籍", "Create membership"), on_click=apply).props("data-testid=membership-submit")
        submit.disable()
        scope_year = roles.get("studyWorkYear") if roles.get("systemAdministrator") else roles.get("headMembershipYear")
        if scope_year is not None:
            year.props("readonly")
            year.set_value(scope_year)
            start.set_value(f"{scope_year}-09-01")
            end.set_value(f"{scope_year+1}-09-01")
        controls = (query, search_button, *pager.buttons, person, year, start, end, form, class_name, role, days, carry,
            fixed, mentoring, directory, reason, preview_button, confirmation, submit)
        desk.arrange(search=(lookup, pager.row, person), history=history,
            classification=classification_root, year=year, dates=(start, end), profile=(form, class_name, role),
            availability=(carry, days), options=(fixed, mentoring, directory),
            confirmation=(reason, preview_button, evidence, confirmation, submit), status=status)
        from nicegui_app.ui.trial_navigation import confirm_native_page_leave, register_page_leave_guard

        async def leave_memberships():
            def locked():
                return state['busy'] or state['classificationSwitching'] or classification_busy()

            if not mutation.alive():
                return False
            if locked():
                mutation.note(L('請先核對原隊籍或分類操作及待處理復原結果。',
                    'Reconcile the membership or classification operation and pending recovery first.'))
                return False
            return await confirm_native_page_leave() and mutation.alive() and not locked()

        register_page_leave_guard(leave_memberships)
        if person_id and membership_id:
            try:
                profiles = await run.io_bound(lambda: service.profiles(person_id))
            except PermissionError:
                mutation.deny()
                return
            except Exception:
                mutation.note(L('未能核對人員／隊籍連結。', 'Could not verify the person/membership link.'))
                return
            if not mutation.alive():
                return
            if membership_id not in {row['membership_id'] for row in profiles}:
                ui.label(L('人員／隊籍連結不符。', 'Person/membership link does not match.')).props('role=alert')
            elif not has_study_work_access(roles):
                mutation.note(L('如要調整分類，請先選擇本學年的隊伍工作範圍；亦可搜尋人員處理隊籍。',
                    'Choose the current team work scope to adjust classification, or search for a person to manage membership.'))
            else:
                # Authorized service resolution, never a name or current-profile guess.
                try:
                    current = await run.io_bound(classification_service.classification, membership_id)
                    direct = await run.io_bound(service.person_option, person_id)
                except PermissionError:
                    mutation.deny()
                    return
                except Exception:
                    mutation.note(L('未能核對所選隊籍。', 'Could not verify the selected membership.'))
                else:
                    if not mutation.alive():
                        return
                    if (current['scope']['personId'] != person_id or current['scope']['membershipId'] != membership_id
                            or direct['id'] != person_id or direct['version'] != current['personVersion']):
                        mutation.note(L('人員／隊籍連結或版本已變更。請重新搜尋核對。',
                                        'The person/membership link or version changed. Search again to verify.'))
                        return
                    state['people'][person_id] = direct
                    person.set_options(_person_options(state['people']))
                    person.set_value(person_id)
                    await selected()
                    await show_classification(membership_id)
        # Attach the normal change handler after the exact deep-link selection is settled.
        if mutation.alive():
            person.on_value_change(selected)
