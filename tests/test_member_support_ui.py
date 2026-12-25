"""Actual member support page callbacks; no browser or owner data involved."""
import asyncio
import inspect
from types import SimpleNamespace

import pytest
from nicegui import core, ui
from nicegui.client import Client
from nicegui.page import page

from nicegui_app.ui.page_routes import support


def find(client, test_id):
    return next(node for node in client.elements.values() if node.props.get("data-testid") == test_id)


def click(client, test_id):
    return next(item.handler for item in find(client, test_id)._event_listeners.values() if item.type == "click")


def run_case(monkeypatch, scenario):
    async def run():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with Client(page("/__member_support_unit")) as client:
            try:
                await scenario(client)
            finally:
                await asyncio.sleep(0)
                client.delete()
    asyncio.run(run())


async def build(monkeypatch, client, *, runner=None, snapshot=None):
    writes, receipts, failures = [], [], []
    if snapshot is None:
        snapshot = dict(expected_behavior="Native expected", actual_behavior="Native actual",
            reproduction_steps="Native step", impact="", consent=True)
    async def javascript(*args, **kwargs):
        return dict(snapshot) if isinstance(snapshot, dict) else snapshot
    async def io(function, *args, **kwargs):
        return function(*args, **kwargs)
    def submit(payload, *, submission_id):
        writes.append((dict(payload), submission_id))
        receipt = {"incidentId": "INC-20990101-1234ABCD", "createdAt": "2099-01-01T00:00:00Z",
            "status": "new", "submissionId": submission_id, "storedLocally": True, "sentExternally": False}
        receipts[:] = [receipt]
        return receipt
    service = SimpleNamespace(receipts=lambda *, original_submission=None: tuple(receipts), submit=submit)
    monkeypatch.setattr(support, "surface", lambda *args, **kwargs: ui.column())
    portal = SimpleNamespace(support=lambda: service)
    monkeypatch.setattr(support, "get_member_portal", lambda: portal)
    monkeypatch.setattr(support, "L", lambda zh, en: zh)
    monkeypatch.setattr(support, "_option_label", lambda key: key)
    monkeypatch.setattr(support.run, "io_bound", io)
    monkeypatch.setattr(ui, "run_javascript", javascript)
    monkeypatch.setattr(support, "record_operator_failure", lambda error, **kwargs: failures.append(error))
    def action(label, *, on_click=None, test_id="", **kwargs):
        button = ui.button(label).props(f"data-testid={test_id}")
        if on_click:
            button.on("click", on_click)
        return button
    monkeypatch.setattr(support, "action", action)
    async def immediate(function, **kwargs):
        result = function()
        kwargs["on_settled"](result)
        return result
    monkeypatch.setattr(support, "_run_with_progress", runner or immediate)
    await support.member_support_page()
    save = click(client, "member-support-submit")
    state = inspect.getclosurevars(save).nonlocals["state"]
    return SimpleNamespace(save=save, state=state, writes=writes, receipts=receipts,
        failures=failures, service=service)


def test_native_text_saved_once_then_new_report_retains_receipt_and_resets_consent(monkeypatch):
    async def scenario(client):
        case = await build(monkeypatch, client)
        await case.save()
        assert case.writes[0][0]["actual_behavior"] == "Native actual"
        await case.save()
        assert len(case.writes) == 1 and case.state["phase"] == "saved"
        await click(client, "member-support-retry")()
        assert len(case.writes) == 1
        assert find(client, "member-support-incident-id").text == case.receipts[0]["incidentId"]
        click(client, "member-support-new")()
        assert case.state["phase"] == "editing" and case.state["intent"] is None
        assert find(client, "member-support-consent").value is False
        assert find(client, "member-support-incident-id").text == case.receipts[0]["incidentId"]
    run_case(monkeypatch, scenario)


def test_early_progress_return_blocks_duplicate_until_real_late_success(monkeypatch):
    async def scenario(client):
        pending = {}
        async def early(function, **kwargs):
            pending.update(function=function, settled=kwargs["on_settled"])
            return support._OPERATION_FAILED
        case = await build(monkeypatch, client, runner=early)
        await case.save()
        assert case.state["inflight"] and case.state["phase"] == "submitting"
        await case.save()
        await click(client, "member-support-retry")()
        click(client, "member-support-new")()
        assert case.writes == [] and case.state["intent"] is not None
        pending["settled"](pending["function"]())
        assert len(case.writes) == 1 and case.state["phase"] == "saved"
        assert case.state["inflight"] is False
    run_case(monkeypatch, scenario)


def test_settled_failure_requires_explicit_retry_of_original_intent(monkeypatch):
    async def scenario(client):
        calls = []
        async def first_failure(function, **kwargs):
            calls.append(function)
            if len(calls) == 1:
                kwargs["on_settled"](support._OPERATION_FAILED)
                return support._OPERATION_FAILED
            result = function()
            kwargs["on_settled"](result)
            return result
        case = await build(monkeypatch, client, runner=first_failure)
        await case.save()
        original = dict(case.state["intent"])
        assert case.state["phase"] == "unresolved" and not case.state["inflight"]
        click(client, "member-support-new")()
        assert case.state["intent"] == original
        await click(client, "member-support-retry")()
        assert case.writes[0][1] == original["id"]
        assert case.writes[0][0] == original["payload"]
    run_case(monkeypatch, scenario)


@pytest.mark.parametrize("uncertain_first", [False, True])
def test_full_inbox_only_releases_a_definitively_refused_new_report(monkeypatch, uncertain_first):
    async def scenario(client):
        attempts = []
        async def runner(function, **kwargs):
            attempts.append(kwargs["operation_reference"])
            kwargs["on_settled"](support._OPERATION_FAILED)
            if not uncertain_first or len(attempts) == 2:
                kwargs["on_failure"](support.SupportCapacityError("full"))
            return support._OPERATION_FAILED
        case = await build(monkeypatch, client, runner=runner)
        await case.save()
        if uncertain_first:
            original = case.state["intent"]
            await click(client, "member-support-retry")()
            assert case.state["phase"] == "unresolved" and case.state["intent"] is original
            assert not find(client, "member-support-expected").enabled
        else:
            assert case.state["phase"] == "editing" and case.state["intent"] is None
            assert find(client, "member-support-expected").enabled
            assert find(client, "member-support-consent").value is False
            assert "未儲存" in find(client, "member-support-result").text
        assert not case.writes and not case.state["inflight"]
    run_case(monkeypatch, scenario)


def test_caller_cancellation_does_not_unlock_original_attempt(monkeypatch):
    async def scenario(client):
        pending, entered = {}, asyncio.Event()
        async def waits(function, **kwargs):
            pending.update(function=function, settled=kwargs["on_settled"])
            entered.set()
            await asyncio.Future()
        case = await build(monkeypatch, client, runner=waits)
        task = asyncio.create_task(case.save())
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert case.state["inflight"]
        pending["settled"](pending["function"]())
        assert case.state["phase"] == "saved" and len(case.writes) == 1
    run_case(monkeypatch, scenario)


@pytest.mark.parametrize("outcome", ["capacity", "revoked", "ended_after_save"])
def test_late_worker_outcome_after_waiter_leaves(monkeypatch, outcome):
    async def scenario(client):
        pending = {}
        async def early(function, **kwargs):
            pending.update(function=function, settled=kwargs["on_settled"])
            return support._OPERATION_FAILED

        case = await build(monkeypatch, client, runner=early)
        await case.save()
        pending["settled"](pending["function"]())
        click(client, "member-support-new")()
        field = find(client, "member-support-expected")
        field.set_value("Second report")
        await case.save()
        if outcome == "ended_after_save":
            result = pending["function"]()
            monkeypatch.setattr(support, "get_member_portal", lambda: object())
        else:
            error = support.SupportCapacityError if outcome == "capacity" else PermissionError
            def refused(*args, **kwargs):
                raise error("Refused")
            case.service.submit = refused
            with pytest.raises(error):
                await asyncio.to_thread(pending["function"])
            result = support._OPERATION_FAILED
        pending["settled"](result)
        assert not case.state["inflight"]
        if outcome == "capacity":
            assert case.state["phase"] == "editing" and field.enabled
            assert field.value == "Second report" and not find(client, "member-support-consent").value
            assert "未儲存" in find(client, "member-support-result").text
        else:
            assert find(client, "member-support-denied")
            assert field.is_deleted and await client._sy_page_leave_guard()
            assert not any(node.props.get("data-testid") == "member-support-incident-id"
                           for node in client.elements.values())
        assert len(case.writes) == (2 if outcome == "ended_after_save" else 1)

    run_case(monkeypatch, scenario)


def test_cancelled_native_capture_has_no_worker_and_keeps_form_editable(monkeypatch):
    async def scenario(client):
        case = await build(monkeypatch, client)
        entered = asyncio.Event()
        async def pending(*args, **kwargs):
            entered.set()
            await asyncio.Future()
        monkeypatch.setattr(ui, "run_javascript", pending)
        task = asyncio.create_task(case.save())
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert case.writes == [] and case.state["phase"] == "editing"
        assert find(client, "member-support-submit").enabled
    run_case(monkeypatch, scenario)


def test_old_readback_cannot_hide_a_newly_committed_receipt(monkeypatch):
    async def scenario(client):
        case = await build(monkeypatch, client)
        entered, release = asyncio.Event(), asyncio.Event()
        async def delayed(function):
            result = function()
            entered.set()
            await release.wait()
            return result
        monkeypatch.setattr(support.run, "io_bound", delayed)
        reading = asyncio.create_task(click(client, "member-support-readback")())
        await asyncio.wait_for(entered.wait(), 2)
        await case.save()
        release.set()
        await reading
        assert find(client, "member-support-incident-id").text == case.state["receipt"]["incidentId"]
    run_case(monkeypatch, scenario)


def test_lost_reply_can_be_checked_beyond_the_twenty_newest_reports(monkeypatch):
    async def scenario(client):
        async def dropped(function, **kwargs):
            function()
            kwargs["on_settled"](support._OPERATION_FAILED)
            return support._OPERATION_FAILED
        case = await build(monkeypatch, client, runner=dropped)
        await case.save()
        original = case.receipts[0]
        assert find(client, "member-support-check").visible
        assert not find(client, "member-support-readback").visible

        def recent(*, original_submission):
            assert original_submission == original["submissionId"]
            others = [dict(original, submissionId=str(i), incidentId="later-" + str(i)) for i in range(20)]
            return [*others, original]

        case.service.receipts = recent
        await click(client, "member-support-check")()
        assert not find(client, "member-support-check").visible
        assert find(client, "member-support-readback").visible
        assert case.state["phase"] == "saved"
        await click(client, "member-support-readback")()
        ids = [n.text for n in client.elements.values() if n.props.get("data-testid") == "member-support-incident-id"]
        assert ids == [original["incidentId"], *("later-" + str(i) for i in range(19))]
        assert len(case.writes) == 1
    run_case(monkeypatch, scenario)


def test_committed_presentation_failure_retains_receipt_and_cannot_resubmit(monkeypatch):
    async def scenario(client):
        case = await build(monkeypatch, client)
        history = find(client, "member-support-receipts")
        original = history.clear
        monkeypatch.setattr(history, "clear", lambda: (_ for _ in ()).throw(RuntimeError("Synthetic refresh failure")))
        await case.save()
        assert case.state["phase"] == "saved" and case.state["receipt"]
        assert len(case.failures) == 1
        await case.save()
        assert len(case.writes) == 1
        monkeypatch.setattr(history, "clear", original)
        await click(client, "member-support-readback")()
        assert find(client, "member-support-incident-id").text == case.state["receipt"]["incidentId"]
    run_case(monkeypatch, scenario)


@pytest.mark.parametrize("snapshot", [False, {"expected_behavior":"x", "actual_behavior":"y", "reproduction_steps":"z", "impact":"", "consent":False}])
def test_unfinished_native_input_or_missing_consent_never_dispatches(monkeypatch, snapshot):
    async def scenario(client):
        case = await build(monkeypatch, client, snapshot=snapshot)
        await case.save()
        assert case.writes == [] and case.state["phase"] == "editing"
    run_case(monkeypatch, scenario)


@pytest.mark.parametrize("error,test_id", [(PermissionError("Revoked"), "member-support-denied"),
                                         (OSError("Synthetic unavailable store"), "member-support-unavailable")])
def test_initial_authority_and_storage_failures_have_distinct_outcomes(monkeypatch, error, test_id):
    async def scenario(client):
        async def io(function): return function()
        def receipts(): raise error
        causes = []
        monkeypatch.setattr(support, "surface", lambda *args, **kwargs: ui.column())
        monkeypatch.setattr(support, "get_member_portal", lambda: SimpleNamespace(support=lambda: SimpleNamespace(receipts=receipts)))
        monkeypatch.setattr(support.run, "io_bound", io)
        monkeypatch.setattr(support, "L", lambda zh,en:zh)
        monkeypatch.setattr(support, "record_operator_failure", lambda cause, **kwargs: causes.append(cause))
        await support.member_support_page()
        assert find(client,test_id)
        assert not any(node.props.get("data-testid") == "member-support-submit" for node in client.elements.values())
        assert causes == ([] if isinstance(error, PermissionError) else [error])
    run_case(monkeypatch, scenario)
