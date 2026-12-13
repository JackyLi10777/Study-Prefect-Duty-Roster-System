"""Lazy browser-local palette; only validated color values cross the wire."""
from collections.abc import Callable

from nicegui.element import Element
from nicegui.events import GenericEventArguments

from nicegui_app.services.export_appearance import ExportAppearance, decode_appearance, encode_appearance
from nicegui_app.services.roster_presentation import SERVICE_NAMES


class AppearanceInput:
    """Reject delayed events; keep invalid input distinct from the last valid palette."""

    def __init__(self):
        self.sequence = -1
        self.value: ExportAppearance | None = ExportAppearance()
        self.error = ""

    def accept(self, packet: object) -> bool:
        if not isinstance(packet, dict) or set(packet) != {"sequence", "appearance"}:
            raise ValueError("Invalid appearance event.")
        sequence = packet["sequence"]
        if type(sequence) is not int or sequence < 0:
            raise ValueError("Invalid appearance sequence.")
        if sequence <= self.sequence:
            return False
        self.sequence = sequence
        try:
            self.value = ExportAppearance() if packet["appearance"] is None else decode_appearance(packet["appearance"])
            self.error = ""
        except ValueError as error:
            self.error = str(error)
        return True


class ExportAppearanceEditor(Element, component="export_appearance.js"):
    def __init__(self, *, english: bool, on_change: Callable[[GenericEventArguments], object], mode: str = "weekly"):
        super().__init__()
        if mode not in {"weekly", "cp", "custom-weekly", "custom-cp", "report"}:
            raise ValueError("Choose a supported appearance preview mode.")
        self._props.update({"defaults": encode_appearance(ExportAppearance()), "english": english, "mode": mode, "serviceNames": SERVICE_NAMES})
        self.on("appearance-change", on_change)

    def acknowledge(self, state: AppearanceInput):
        self.run_method("acknowledge", state.sequence, not state.error)

    def release_image(self):
        self.run_method("releaseImage")
