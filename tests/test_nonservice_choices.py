"""Corrections stay with a single published duty, including its revision."""
import asyncio
from types import SimpleNamespace

from nicegui import core, ui
from nicegui.client import Client
from nicegui.page import page

from nicegui_app.ui import nonservice_corrections as corrections
from nicegui_app.ui.member_mutation import MemberMutation


def test_current_and_former_assignment_never_share_the_same_note(monkeypatch):
    current = dict(cell="same-duty", personId="current", name="合成甲", className="4A",
                   date="2026-10-26", business="study_room", room="407", seatIndex=1,
                   multipleSeats=False, points=2, revision=0, notServed=False, reason="",
                   currentAssignment=True, editable=True)
    former = dict(current, personId="former", name="合成乙", className="4B", revision=1,
                  currentAssignment=False, notServed=True, reason="原更正原因")

    def snapshot(identity):
        return dict(publicationId=identity, publicationVersion=2,
                    rows=[current.copy(), former.copy()], history=[])

    async def io(call, *args, **kwargs):
        return call(*args, **kwargs)

    async def exercise():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        monkeypatch.setattr(corrections.run, "io_bound", io)
        with Client(page("/__correction_test")) as client:
            try:
                with ui.column() as content:
                    owner = MemberMutation(content, ui.label(), describe=lambda _: "", test_id="parent")
                await corrections.open_nonservice_corrections(
                    None, "roster", owner, service=SimpleNamespace(snapshot=snapshot))
                fields = {node.props.get("data-testid"): node for node in client.elements.values()}
                duty, note = fields["nonservice-duty"], fields["nonservice-reason"]
                detail, status = fields["nonservice-selected-detail"], fields["nonservice-current"]
                assert "4A" in corrections.duty_label(current) and "2" in status.text
                note.set_value("甲的原因")
                duty.set_value(corrections.duty_key(former))
                assert not note.value and former["reason"] in detail.text
                assert "不會增加" in status.text or "will not add" in status.text
                note.set_value("撤回原因")
                duty.set_value(corrections.duty_key(current))
                assert note.value == "甲的原因" and not detail.visible
                duty.set_value(corrections.duty_key(former))
                assert note.value == "撤回原因"
            finally:
                client.delete()

    asyncio.run(exercise())
