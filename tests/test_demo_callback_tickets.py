"""Retained UI callbacks cannot acquire a later Demo identity or reset context."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

from nicegui_app.demo_contract import DemoLease
import nicegui_app.ui.demo_routes as routes


class Element:
    def __init__(self, value=None, handler=None):
        self.value, self.handler, self.is_deleted = value, handler, False
    def classes(self, *_args, **_kwargs): return self
    def props(self, *_args, **_kwargs): return self
    def on_value_change(self, handler): self.handler = handler; return self
    def set_value(self, value): self.value = value
    def set_text(self, value): self.value = value
    def set_visibility(self, value): self.visible = value
    def set_enabled(self, value): self.enabled = value
    def bind_visibility_from(self, *_args): return self
    def bind_enabled_from(self, *_args): return self
    def clear(self): pass
    def __enter__(self): return self
    def __exit__(self, *_args): pass


class UI:
    def __init__(self): self.buttons, self.selects, self.checks = [], [], []
    def timer(self, _interval, callback, **_kwargs): self.check_access=callback
    def link(self, *_args): return Element()
    def column(self): return Element()
    def row(self): return Element()
    def label(self, *_args): return Element()
    def textarea(self, *_args, **_kwargs): return Element("")
    def number(self, *_args, value=None, **_kwargs): return Element(value)
    def checkbox(self, label, value=False):
        item=Element(value); self.checks.append((label,item)); return item
    def select(self, *_args, value=None, **_kwargs):
        item=Element(value); self.selects.append(item); return item
    def button(self, label, on_click):
        item=Element(handler=on_click); self.buttons.append((label,item)); return item


class Mutation:
    def __init__(self, *_args, **_kwargs):
        self.disposed=False; self.busy=False; self.notes=[]
        self.receipt=SimpleNamespace(props={})
    def alive(self): return not self.disposed
    def dispose(self): self.disposed=True
    def unresolved(self): return False
    def blocked(self): return self.disposed
    def note(self, text): self.notes.append(text)
    def deny(self): self.disposed=True
    receipt_matches=staticmethod(lambda *_args: True)


class Registry:
    def __init__(self, lease): self.active=lease; self.calls=[]; self.transitions=[]
    def alive(self, lease): return lease == self.active
    def call(self, lease, operation, payload):
        assert lease == self.active
        self.calls.append((lease,operation,payload))
        return {"added":[],"removals":[]}
    def select_role(self, lease, role):
        assert lease == self.active
        self.transitions.append(("role",lease,role))
        self.active=replace(lease, role=role, generation=lease.generation+1)
        return self.active
    def reset(self, lease):
        assert lease == self.active
        self.transitions.append(("reset",lease))
        self.active=replace(lease,context_id="b"*32,generation=1,ticket="new-ticket")
        return self.active
    def stop_context(self, lease):
        assert lease == self.active
        self.transitions.append(("stop",lease))
        self.active=None


def fixture(monkeypatch, role="member"):
    ui=UI(); monkeypatch.setattr(routes,"ui",ui); monkeypatch.setattr(routes,"DemoMutation",Mutation)
    monkeypatch.setattr(routes,"L",lambda zh,en: zh)
    monkeypatch.setattr("nicegui_app.ui.member_availability_editor.L", routes.L)
    async def inline(function,*args,**kwargs): return function(*args,**kwargs)
    monkeypatch.setattr(routes.run,"io_bound",inline)
    lease=DemoLease("a"*32,1,role,"client","owner","ticket")
    registry=Registry(lease)
    client=SimpleNamespace(id="client",on_delete=lambda callback: None)
    page=routes._DemoPage(registry,"owner",client); page.lease=lease
    tickets=[]
    async def no_refresh(ticket): tickets.append(ticket)
    page.refresh=no_refresh
    asyncio.run(page.render())
    return page,registry,ui,tickets


def find(ui, fragment):
    return next(item.handler for label,item in ui.buttons if fragment in label)


def test_retained_member_a_save_cannot_rebind_to_member_b_same_version(monkeypatch):
    page,registry,ui,tickets=fixture(monkeypatch)
    ticket=tickets[-1]
    page.member({"home":{"name":"A","ownDuties":[]},"availability":{"days":["MONDAY"],"version":1},
        "notifications":{"items":[]},"exchanges":{"items":[]},"requests":{"items":[]}},ticket)
    saved=find(ui,"確認儲存")
    added=ui.checks[1][1]
    added.value=True
    added.handler(None)
    deferred=ui.check_access
    asyncio.run(deferred())
    assert len(registry.calls) == 1 and registry.calls[0][:2] == (ticket.lease, "member.availability.preview")
    next(control for label,control in ui.checks if "核對以上變更" in label).value=True
    old_role_change=ui.selects[0].handler
    asyncio.run(old_role_change(SimpleNamespace(value="member_counterpart")))
    assert page.lease.role == "member_counterpart"
    before=list(registry.calls)
    asyncio.run(deferred())
    asyncio.run(saved())
    assert registry.calls == before and not page.mutation.notes


def test_retained_reset_stop_and_role_callbacks_cannot_dispatch_into_new_context(monkeypatch):
    page,registry,ui,tickets=fixture(monkeypatch,"workspace")
    ticket=tickets[-1]
    old_stop=find(ui,"停止演示")
    old_role=ui.selects[0].handler
    page.workspace({"scenarioTimeUtc":"2026-11-02T07:00:00Z","people":[]},ticket)
    old_reset=find(ui,"清除並重設")
    asyncio.run(old_reset())
    assert page.lease.context_id == "b"*32
    before=list(registry.transitions)
    asyncio.run(old_reset())
    asyncio.run(old_stop())
    asyncio.run(old_role(SimpleNamespace(value="head")))
    assert registry.transitions == before and page.lease.context_id == "b"*32


def test_idle_lease_check_clears_stale_role_only(monkeypatch):
    page, registry, ui, tickets = fixture(monkeypatch)
    retained_check = ui.check_access
    asyncio.run(ui.selects[0].handler(SimpleNamespace(value="member_counterpart")))
    asyncio.run(retained_check())
    assert page.matches(tickets[-1])
    registry.active = None
    asyncio.run(ui.check_access())
    assert page.lease is None and tickets[-1].mutation.disposed


def test_read_and_write_reject_old_mutation_even_when_lease_is_unchanged(monkeypatch):
    page,registry,ui,tickets=fixture(monkeypatch)
    old=tickets[-1]
    asyncio.run(page.render())
    assert page.lease == old.lease and page.mutation is not old.mutation
    assert asyncio.run(page.read(old,"member.availability.preview",{"days":[],"expectedVersion":1})) is None
    asyncio.run(page.write(old,"member.availability.save",{"days":[],"expectedVersion":1,"reason":"old"}))
    assert registry.calls == []
