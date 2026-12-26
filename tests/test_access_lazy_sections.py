import asyncio
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from nicegui import core, ui
from nicegui.client import Client

from nicegui_app.access_context import AccessMode, Capability
from nicegui_app.ui.page_routes import access


@pytest.mark.parametrize("mode", [AccessMode.ADMIN, AccessMode.GUEST])
def test_access_summary_does_not_construct_technical_workflow_until_first_use(monkeypatch, mode):
    async def run():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        monkeypatch.setattr(access, "page_shell", lambda _: nullcontext())
        monkeypatch.setattr(access, "t", lambda key, **kw: key)
        monkeypatch.setattr(access, "_is_guest_mode", lambda: mode is AccessMode.GUEST)
        monkeypatch.setattr(access, "_render_restricted_capability", lambda **_: None)
        calls = []
        monkeypatch.setattr(access, "get_workflow", lambda: calls.append("workflow"))
        monkeypatch.setattr(access, "render_access_control_console", lambda _: calls.append("console"))
        monkeypatch.setattr(access, "current_page_context", lambda: SimpleNamespace(
            principal=SimpleNamespace(subject="fictional operator", expires_at=None, mode=mode),
            capabilities=(), require=lambda cap: calls.append(cap)), raising=False)
        with Client(ui.page("/test-access-lazy")) as client:
            try:
                access.access_control_page()
                assert calls == []
                summaries = [e for e in client.elements.values() if e._props.get("data-testid") == "access-status-summary"]
                assert len(summaries) == 1
                panels = [e for e in client.elements.values() if e._props.get("data-testid") == "access-technical-controls"]
                if mode is AccessMode.GUEST:
                    assert panels == []
                else:
                    for _ in range(20):
                        panels[0].set_value(True)
                        panels[0].set_value(False)
                    assert calls == [Capability.EXTERNAL_DELIVERY, "workflow", "console"]
            finally:
                await asyncio.sleep(0)
                client.delete()
    asyncio.run(run())


@pytest.mark.parametrize(("public_site", "expected"), [
    ("https://team.example.test/", "https://team.example.test"),
    ("", "http://127.0.0.1:8241"),
    ("https://team.example.test/?preview=yes", "http://127.0.0.1:8241"),
])
def test_copy_website_keeps_the_viewer_origin_separate(monkeypatch, public_site, expected):
    from nicegui_app.ui import access_control as console

    async def run():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        monkeypatch.setenv("SING_YIN_PUBLIC_URL", public_site)
        monkeypatch.setenv("SING_YIN_PORT", "8241")
        monkeypatch.setattr(console, "_external_share_allowed", lambda: True)
        monkeypatch.setattr(console, "_public_share_service", lambda *args, **kwargs: object())
        monkeypatch.setattr(console, "t", lambda key, **kw: key)
        monkeypatch.setattr(console.PublicRosterShareSettings, "from_environment",
            staticmethod(lambda: SimpleNamespace(configured=True, base_url="https://viewer.example.test")))
        actions, copied = {}, []

        async def copy(value, **kw):
            copied.append(value)

        def action(label, *, on_click, test_id, **kwargs):
            actions[test_id] = (label, on_click)

        monkeypatch.setattr(console, "action", action)
        monkeypatch.setattr(console, "_copy_value", copy)
        with Client(ui.page("/test-console-origin")) as client:
            try:
                console.render_access_control_console(SimpleNamespace(pending_external_share_revocations=lambda: []))
                label, callback = actions["access-copy-address"]
                assert label == ("access_copy_address" if expected.startswith("https:") else "access_copy_host")
                await callback()
                assert copied == [expected]
            finally:
                await asyncio.sleep(0)
                client.delete()

    asyncio.run(run())


def test_revocation_progress_binds_the_service_on_the_page(monkeypatch):
    from threading import get_ident
    from nicegui_app.ui import access_control as console

    page_thread = get_ident()
    sent = []

    def bind(workflow):
        assert get_ident() == page_thread
        return SimpleNamespace(revoke_share=lambda key: sent.append((key, get_ident())))

    async def run_worker(task, **kwargs):
        return await asyncio.to_thread(task)

    monkeypatch.setattr(console, "_public_share_service", bind)
    monkeypatch.setattr(console, "_run_with_progress", run_worker)
    assert asyncio.run(console.revoke_roster_shares(object(), ("obsolete",))) == (1, 0)
    assert len(sent) == 1 and sent[0][0] == "obsolete" and sent[0][1] != page_thread


@pytest.mark.parametrize("revoke_before", ["expand", "search", "more"])
def test_excluded_prefects_require_current_access(monkeypatch, revoke_before):
    from nicegui import run
    from nicegui_app.ui.candidate_labels import render_excluded_people

    async def exercise():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        checked, denied = asyncio.Event(), asyncio.Event()
        active = revoke_before != "expand"

        def require_access():
            if not active:
                raise PermissionError
            checked.set()

        async def inline(call):
            return call()

        monkeypatch.setattr(run, "io_bound", inline)
        people = [SimpleNamespace(id=str(i), name=f"Prefect {i}") for i in range(21)]
        excluded = [SimpleNamespace(person=p, reasons=("weekday",)) for p in people]
        with Client(ui.page("/test-review-access")) as client:
            try:
                render_excluded_people(excluded, {p.id: "4A" for p in people}, test_id="unavailable",
                                       require_access=require_access, on_denied=denied.set)
                panel = next(e for e in client.elements.values() if isinstance(e, ui.expansion))
                panel.set_value(True)
                if active:
                    await asyncio.wait_for(checked.wait(), 2)
                    assert any("Prefect 0" in e.text for e in client.elements.values() if isinstance(e, ui.label))
                    active = False
                    if revoke_before == "search":
                        next(e for e in client.elements.values() if isinstance(e, ui.input)).set_value("Prefect 20")
                    else:
                        more = next(e for e in client.elements.values() if isinstance(e, ui.button))
                        next(h for h in more._event_listeners.values() if h.type == "click").handler(None)
                await asyncio.wait_for(denied.wait(), 2)
                assert all("Prefect 20" not in e.text for e in client.elements.values() if isinstance(e, ui.label))
            finally:
                client.delete()

    asyncio.run(exercise())
