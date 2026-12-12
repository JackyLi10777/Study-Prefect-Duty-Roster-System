"""Optional aliases and locations keyed by the existing seat number."""
import json
from nicegui.element import Element
from nicegui_app.ui.roster_ui_common import L


class SeatDisplayEditor(Element, component="seat_display.js"):
    def __init__(self, value, *, on_change=None):
        super().__init__()
        self._props.update(initial=json.loads(value), labels={
            "title": L("個別當值名稱及地點", "Names and locations for individual duties"),
            "help": L("需要不同名稱或地點時才填寫。按此崗位的所需人數選擇次序。",
                      "Only add a name or location when a duty needs one. Choose a number within the required staffing for this post."),
            "seat": L("當值次序", "Duty number"),
            "name": L("顯示名稱", "Display name"),
            "location": L("當值地點", "Duty location"),
            "add": L("加入個別當值設定", "Add individual duty details"),
            "remove": L("移除個別當值設定", "Remove individual duty details"),
        })
        if on_change:
            self.on("seat-display-change", on_change)
