"""Directory table presentation; edit state and all commands stay in Python."""
from nicegui.element import Element


def directory_action(payload, identities):
    if not isinstance(payload, dict):
        return None
    identity, action = payload.get("id"), payload.get("action")
    if not isinstance(identity, str) or identity not in identities or not isinstance(action, str):
        return None
    return (action, identity) if action in {"edit", "latest", "reapply"} else None


DIRECTORY_COLUMN_SORTS = {
    "name": ("name_asc", "name_desc"),
    "grade": ("grade_asc", "grade_desc"),
    "className": ("class_asc", "class_desc"),
    "role": ("role_desc", "role_asc"),
}


class DirectoryTable(Element, component="directory_cards.js"):
    def __init__(self, rows, labels, *, sort, focus_sort, on_sort, on_edit, on_latest, on_reapply):
        super().__init__()
        order = {}
        for column, (ascending, descending) in DIRECTORY_COLUMN_SORTS.items():
            if sort == ascending:
                order[column] = "ascending"
            elif sort == descending:
                order[column] = "descending"
        self._props.update(rows=rows, labels=labels, order=order, focusSort=focus_sort)

        def dispatch_sort(event):
            column = event.args
            if isinstance(column, str) and column in DIRECTORY_COLUMN_SORTS:
                ascending, descending = DIRECTORY_COLUMN_SORTS[column]
                on_sort(column, descending if sort == ascending else ascending)

        self.on("sort", dispatch_sort)
        identities = {row["id"] for row in rows}
        def dispatch(event):
            intent = directory_action(event.args, identities)
            if intent is None:
                return
            action, identity = intent
            {"edit": on_edit, "latest": on_latest, "reapply": on_reapply}[action](identity)
        self.on("action", dispatch)
