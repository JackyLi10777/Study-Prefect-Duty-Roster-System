"""Source-owned presentation of authorized exchange projections; no mutations."""
from pathlib import Path
from urllib.parse import urlencode
from nicegui import run, ui
from roster_core.publication import PublicationError
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.components import dialog
from nicegui_app.ui.navigation import navigate_to
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.i18n import t
from nicegui_app.ui.member_workbench import member_chrome
from nicegui_app.ui.workflow_navigation import render_page_shortcuts
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.person_labels import person_details, person_label
from nicegui_app.ui.date_display import date_range_text


def exchange_chrome(root, title, links):
    ui.add_css(Path(__file__).with_suffix('.css').read_text(encoding='utf8'))
    root.classes('exchange-workbench')
    member_chrome(root)
    ui.label(title).props('role=heading aria-level=1').classes('text-2xl font-semibold')
    render_page_shortcuts(links, label=L('調更相關入口', 'Exchange shortcuts'))


def request_chrome(root, title):
    links = [(L("調更說明", "Exchange guide"), "/members/help#exchange")]
    if not getattr(root, "_trial_navigation_enabled", False):
        links.insert(0, (L("返回我的當值", "Back to my duties"), "/members"))
    exchange_chrome(root, title, links)


def review_problem(mutation, message):
    """Keep feedback within reach when a long request ends below the live status."""
    if not mutation.alive():
        return
    mutation.note(message)
    mutation.client.run_javascript(f"""requestAnimationFrame(() => {{
        const status = document.getElementById({mutation.receipt.html_id!r});
        if (!status?.getClientRects().length || !status.textContent.trim()) return;
        const top = document.querySelector('.trial-global-bar')?.getBoundingClientRect().bottom || 0;
        const bounds = status.getBoundingClientRect();
        if (bounds.top < top || bounds.bottom > innerHeight) {{
            status.scrollIntoView({{block:'center', behavior:'instant'}});
            status.focus({{preventScroll:true}});
        }}
    }})""")


async def timed_proposal(portal, read):
    """Display the current school clock without adding UI fields to the consent fingerprint."""
    return await run.io_bound(lambda: (read(), portal.readiness().get("timezone")))


async def recheck_request(portal, mutation, publication, source, version, submit, feedback, *, rejected=True):
    """Resolve this person's duty after a rejection or a read-only conflict."""
    from nicegui_app.services.member_exchange_validation import seat
    message = L("這次申請未送出。已保留原因，請重新核對安排。",
                "Request not sent. Your reason is still here. Review the duty again.")
    try:
        key = seat(source).value
        month = await run.io_bound(portal.duty_month, source["date"][:7])
    except PermissionError:
        mutation.deny()
        return True
    except Exception:
        if rejected:
            review_problem(mutation, message)
        return False
    if mutation.blocked() or submit.is_deleted or (rejected and not mutation.did_not_commit()):
        return False
    duty = next((row for row in month["duties"] if row["scheduleId"] == publication and row["seat"] == key), None)
    active = duty and duty.get("reservation")
    if active:
        message = L("這一更已有申請，未有重複送出。",
                    "A request already exists for this duty. Your changes were not sent.")
        href = "/members/exchanges/" + active["requestId"]
        label = L("查看現有申請", "View existing request")
    elif duty is None or duty["version"] != version:
        message = L("這次申請未送出。請先查看最新當值安排。",
                    "Request not sent. Check your current duties first.")
        href = "/members"
        label = L("查看我的當值", "View my duties")
    else:
        if rejected:
            review_problem(mutation, message)
        return False
    if not rejected:
        message = (L("這一更已有申請。", "There is already a request for this duty.") if active else
                   L("這一更的安排已更改。", "Your duty has changed."))
    first_notice = submit.visible
    submit.set_visibility(False)
    mutation.note("")
    feedback.clear()
    with feedback:
        update = ui.label(message).props("role=status tabindex=-1 data-testid=duty-already-updated")
        render_page_shortcuts([(label, href)], label=L("最新安排", "Current arrangements"))
    if not first_notice:
        return True
    mutation.client.run_javascript(f"""requestAnimationFrame(() => {{
        const update = document.getElementById({update.html_id!r});
        update?.scrollIntoView({{block:'center', behavior:'instant'}});
        update?.focus({{preventScroll:true}});
    }})""")
    return True


def review_failure(error, *, cover=False):
    # The roster validator is authoritative. Do not expose another member's
    # timetable or the original exception text.
    if isinstance(error, PublicationError) or str(error) == "The chosen counterpart is no longer eligible.":
        conflict = (L("這樣安排會令同一人同日重複或連日當值。", "This would put someone on duty twice in one day or on consecutive days.")
                    if "duplicate or consecutive duties" in str(error.__cause__) else
                    L("這項安排不符合目前的當值要求。", "This arrangement does not meet the current duty requirements."))
        return conflict + (L("請另選代崗人選。", " Choose another prefect.") if cover else L("請另選一更。", " Choose another duty."))
    if isinstance(error, WorkflowConflictError):
        if "cutoff" in str(error):
            return L("已過申請期限。如仍需調更，請聯絡 Head。", "The request deadline has passed. Contact the Head if you still need a change.")
        return L("當值安排已更新。請先核對最新安排。", "The duty has changed. Check the latest arrangement before continuing.")
    return L("暫時未能核對安排。已保留輸入，請稍後再試。", "We couldn’t check the arrangement. Your entries are still here. Try again shortly.")


def no_request_candidates(message, *, test_id):
    ui.label(message).props("role=status data-testid=duty-request-unavailable")
    ui.button(L("重新核對人選", "Check again"), on_click=ui.navigate.reload).props(f"outline data-testid={test_id}")


def has_cover_candidates(choices):
    if choices["items"]:
        return True
    no_request_candidates(L("目前沒有可代崗的風紀。可改選申請方式，或稍後再試。",
                            "No prefect is available to cover. Try another request method or check again later."),
                          test_id="cover-recheck")
    return False


def proposal_people(proposal):
    people = {item["personId"]: item["name"] for item in (*proposal.get("before", ()), *proposal.get("after", ())) if item.get("personId")}
    return person_details((identity, name, "") for identity, name in people.items())


def room_label(item):
    room = str(item.get("room") or "")
    if room.isdecimal():
        room = L(f"{room} 室", f"Room {room}")
    return room


def duty_view(item, name=None):
    ui.label(name if name is not None else item['name']).classes('exchange-person')
    ui.label(f"{date_range_text(item['date'],item['date'])} · {item['serviceStart']}–{item['serviceEnd']}").classes('exchange-duty-time')
    post = business_label(item['post'], item.get('postLabel'), item.get('postLabelZh'))
    ui.label(" · ".join(filter(None, (post, room_label(item)))))


def source_view(item):
    with ui.element('section').classes('exchange-source').props('data-testid=exchange-source'):
        ui.label(L('你目前的當值', 'Your current duty')).props('role=heading aria-level=2').classes('font-semibold')
        duty_view(item)


_REQUEST_PATHS = {
    'exchange': '/members/exchanges/new',
    'oneWayCover': '/members/cover/new',
    'reciprocal': '/members/reciprocal/new',
}


def _alternative_methods(portal, method, publication, source, version):
    """Read only the alternatives available for this exact effective duty."""
    policy = portal.readiness()
    if policy['exchange']:
        return ()
    # Checks active membership, regular publication, ownership, reservation and cutoff.
    swap = portal.exchange_choices(publication, source, expected_version=version)
    methods = []
    if method != 'exchange' and any(not duty['reserved'] for duty in swap['targets']):
        methods.append('exchange')
    covers = [kind for kind in ('oneWayCover', 'reciprocal') if kind != method and not policy[kind]]
    if covers:
        # Both cover forms use the same verified, off-duty candidate pool.
        people = portal.reciprocal_choices(publication, source)
        if people['version'] != version:
            raise WorkflowConflictError('Roster changed while checking request methods.')
        if people['total']:
            methods.extend(covers)
    return tuple(methods)


def request_method_switch(portal, mutation, method, publication, source, version, fields, busy):
    labels = {
        'exchange': t('member_request_swap'),
        'oneWayCover': t('member_request_cover_without_return'),
        'reciprocal': t('member_request_cover_with_return'),
    }
    choosing = False

    def locked():
        if mutation.blocked() or mutation.navigation_locked() or busy():
            mutation.note(L('請先留在本頁核對目前操作及收據。', 'Stay on this page to review the current action and its receipt.'))
            return True
        return False

    async def choose():
        nonlocal choosing
        if choosing or locked():
            return
        choosing = True
        original_version = version()
        try:
            options = await run.io_bound(_alternative_methods, portal, method, publication, source, original_version)
            if locked():
                return
            if original_version != version():
                raise WorkflowConflictError('Roster changed.')
            if not options:
                mutation.note(L('這次當值目前沒有其他可用的申請方式。', 'No other request method is available for this duty.'))
                return
            original_inputs = tuple(field.value for field in fields)
            changed = any(original_inputs)
            post = business_label(source['post'], source.get('postLabel'), source.get('postLabelZh'))
            with mutation.protected, dialog(title=L('改選申請方式', 'Change request method'),
                    description=f"{date_range_text(source['date'], source['date'])} · {post} · v{original_version}",
                    consequence=L('改選會放棄本頁已填內容。新申請須重新預覽及同意。',
                                  'Switching discards this form’s entries. Review the new proposal and consent again.') if changed else None) as modal:
                ui.button(L('留在本頁', 'Stay on this page'), on_click=lambda: modal.submit(None)).props('flat')
                for kind in options:
                    caption = L('放棄輸入並改選', 'Discard and switch to ') + labels[kind] if changed else labels[kind]
                    ui.button(caption, on_click=lambda choice=kind: modal.submit(choice)).props('outline')
            try:
                choice = await modal
            finally:
                if not modal.is_deleted:
                    modal.delete()
            if choice not in options or locked():
                return
            # The chooser can stay open across a cutoff, reservation or policy change.
            current = await run.io_bound(_alternative_methods, portal, method, publication, source, original_version)
            if locked():
                return
            if original_version != version() or choice not in current:
                raise WorkflowConflictError('Request method is no longer available.')
            if original_inputs != tuple(field.value for field in fields):
                mutation.note(L('表單內容已變，請重新選擇申請方式。', 'Your form has changed. Choose the request method again.'))
                return
            destination = _REQUEST_PATHS[choice] + '?' + urlencode({
                'publication': publication, 'date': source['date'], 'post': source['post'],
                'index': source['seatIndex'], 'version': original_version})
            navigate_to(destination)
        except PermissionError:
            mutation.deny()
        except (ValueError, WorkflowConflictError):
            mutation.note(L('當值安排或申請條件已變，請回到「我的當值」核對。', 'The duty or its eligibility has changed. Check My duties.'))
        except Exception:
            if mutation.alive():
                mutation.note(L('未能讀取可用方式。已填內容保留，請稍後再試。', 'Could not load the available methods. Your entries are retained; try again.'))
        finally:
            choosing = False

    ui.button(L('改選申請方式', 'Change request method'), on_click=choose).props('flat type=button')


def duty_context(item):
    post = business_label(item['post'], item.get('postLabel'), item.get('postLabelZh'))
    seat = str(item['seatIndex'])
    return (date_range_text(item['date'],item['date']), f"{item['serviceStart']}–{item['serviceEnd']}", f"{post} ({seat})", room_label(item))


def duty_change(before, after, *, original, proposed, names=None, test_id="request-reviewed-arrangement"):
    """Show the shared seat once, keeping any differing seat details on their own side."""
    left, right = duty_context(before), duty_context(after)
    with ui.element("section").classes("duty-change").props(f"data-testid={test_id}"):
        for group in (slice(0, 2), slice(2, 4)):
            shared = [a for a, b in zip(left[group], right[group]) if a == b and a]
            if shared:
                ui.label(" · ".join(shared)).classes("duty-change-context")
        with ui.element("dl").classes("duty-change-people"):
            for side, label, item, fields in (("before", original, before, left), ("after", proposed, after, right)):
                with ui.element("div").props(f"data-testid=exchange-{side}"):
                    with ui.element("dt"):
                        ui.label(label)
                    with ui.element("dd"):
                        if side == "after":
                            ui.label("→").classes("duty-change-arrow").props("aria-hidden=true")
                        detail = names.get(item.get("personId"), "") if names else ""
                        ui.label(person_label(item["name"], detail)).classes("duty-change-person")
                        difference = [v or L("未指定房間", "Room not specified") for v, a, b in zip(fields, left, right) if a != b]
                        if difference:
                            ui.label(" · ".join(difference)).classes("duty-change-context")


def arrangement_view(proposal, *, applied=False):
    names = proposal_people(proposal)
    original = L("原定當值", "Originally assigned")
    proposed = L("當時已套用", "Applied at the time") if applied else L("提議當值", "Proposed")
    if proposal.get("kind") == "DRAFT_RECIPROCAL_RETURN":
        original = L("草稿原定", "Draft assignment")
    for old, new in zip(proposal["before"], proposal["after"]):
        duty_change(old, new, original=original, proposed=proposed, names=names)
