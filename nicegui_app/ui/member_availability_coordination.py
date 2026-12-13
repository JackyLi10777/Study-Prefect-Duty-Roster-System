"""Lazily mounted Head choices for request review or direct maintenance.

The two loaders are domain-specific read-only operations; no writes live here.
"""
from roster_policy.configurable import parse_business_id
from nicegui_app.ui.date_display import date_range_text
from nicegui import run, ui

from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.member_surface import L


def affected_duty_label(row):
    period = date_range_text(row['date'], row['date'])
    if row.get("serviceTime"):
        period += " · " + row["serviceTime"]
    post = business_label(parse_business_id(row['post']), row.get('postLabel'), row.get('postLabelZh'))
    separator = "\n" if row.get("serviceTime") else " · "
    return f"{period}{separator}{post} #{row['seatIndex']} · v{row['version']}"


class CoordinationEditor:
    def __init__(self, portal, request, preview, *, changed, owner, candidate_loader=None, preview_loader=None):
        self.portal, self.request, self.preview, self.changed = portal, request, preview, changed
        self.owner, self.disposed = owner, False
        ui.context.client.on_delete(self.dispose)
        self.candidate_loader = candidate_loader or (lambda assignment: self.portal.availability_resolution_candidates(
            self.request["id"], assignment, expected_version=self.request["version"]))
        self.preview_loader = preview_loader or (lambda intent: self.portal.preview_availability_coordination(
            self.request["id"], intent, expected_version=self.request["version"]))
        self.rows = []
        self.busy = False
        self.sequence = 0
        self.intent_generation = 0
        self.reviewed = None
        ui.add_css('.sy-member-coordination .q-radio, .sy-member-review-choice .q-radio { min-height: 44px; }')
        ui.label(L("處理受影響的當值", "Resolve affected duties")).classes("text-lg font-semibold")
        ui.label(L("這是 Head 協調更正，不代表其他成員已同意互調。核對整組結果後才會一起生效。", "This is a Head correction, not another member's exchange consent. Nothing applies before full review and confirmation."))
        self.fields = ui.column().classes("w-full gap-3 sy-member-coordination")
        ui.button(L("清除本次協調選擇", "Clear these coordination choices"), on_click=self.clear).props("flat").classes("min-h-11")
        self.summary = ui.column().classes("w-full gap-2").props("role=status aria-live=polite data-testid=coordination-preview")
        self.refresh(preview)

    @staticmethod
    def identity(item):
        return item["scheduleId"], item["date"], item["post"], item["seatIndex"]

    def alive(self):
        return not self.disposed and self.owner.alive() and not self.fields.is_deleted and not self.summary.is_deleted

    def dispose(self):
        self.disposed = True
        self.sequence += 1
        self.intent_generation += 1
        self.reviewed = None

    def invalidate(self):
        if not self.alive():
            return
        self.intent_generation += 1
        self.reviewed = None
        self.summary.clear()
        self.changed()

    def dirty(self):
        return self.alive() and any(row["action"].value is not None for row in self.rows)

    def clear(self):
        if self.busy or not self.alive() or self.owner.unresolved():
            return
        for row in self.rows:
            row["action"].set_value(None)
            if row["select"]:
                row["select"].set_value(None)
        self.invalidate()

    def refresh(self, preview):
        if not self.alive():
            return
        prior = {self.identity(row["assignment"]): (row["action"].value,
            row["select"].value if row["select"] else None, row["select"].options if row["select"] else {}) for row in self.rows}
        self.preview = preview
        self.sequence += 1
        self.fields.clear()
        self.rows = []
        with self.fields:
            for assignment in preview["affected"]:
                with ui.column().classes("w-full gap-2 border-b pb-3").props("data-testid=coordination-assignment"):
                    ui.label(affected_duty_label(assignment)).classes("font-medium whitespace-pre-line").style("overflow-wrap:anywhere")
                    old_action, old_person, old_options = prior.get(self.identity(assignment), (None, None, {}))
                    action = ui.radio({"keep": L("保留本次安排", "Retain this duty"), "replace": L("選擇替補", "Choose a replacement"),
                        "vacant": L("明確留空", "Explicitly leave vacant")}, value=old_action).classes("min-h-11")
                    row = {"assignment": assignment, "action": action, "select": None, "load": None, "loading": False,
                        "options": old_options, "person": old_person}
                    row["holder"] = ui.column().classes("w-full gap-2")
                    self.rows.append(row)
                    action.on_value_change(lambda _, row=row: self.choose(row))
                    if old_action == "replace":
                        self.choose(row)
        self.invalidate()

    def choose(self, row):
        if not self.alive() or row not in self.rows:
            return
        if row["action"].value == "replace" and row["select"] is None:
            with row["holder"]:
                row["select"] = ui.select(row["options"], value=row["person"], with_input=True,
                    label=L("替補人員（必選）", "Replacement (required)")).classes("sy-choice-wrap w-full").props("data-testid=coordination-candidate", remove="hide-selected fill-input")
                row["select"].on_value_change(lambda _: self.invalidate())
                row["load"] = ui.button(L("載入／更新合資格人員", "Load / refresh eligible people"), on_click=lambda: self.load(row)).props("outline data-testid=coordination-load").classes("min-h-11")
                row["message"] = ui.label().props("role=status")
        row["holder"].set_visibility(row["action"].value == "replace")
        self.invalidate()

    async def load(self, row):
        if self.busy or row["loading"] or not self.alive() or self.owner.unresolved() or row not in self.rows:
            return
        row["loading"] = True
        row["load"].disable()
        self.invalidate()
        sequence = self.sequence
        try:
            result = await run.io_bound(self.candidate_loader, row["assignment"])
            if not self.alive() or sequence != self.sequence or row not in self.rows:
                return
            options = {item["id"]: item["name"] for item in result["eligible"]}
            selected = row["select"].value
            # Preserve an obsolete selection visibly for correction; never pick
            # the first candidate or silently turn it into vacancy.
            if selected and selected not in options:
                options[selected] = L("原選擇已不合資格，請重新選擇", "Previous choice no longer eligible; choose again")
            row["select"].set_options(options, value=selected)
            row["message"].set_text(L(f"{len(result['eligible'])} 位可選；其他人不符合本次安排條件。", f"{len(result['eligible'])} eligible; others do not meet this assignment's conditions."))
            self.invalidate()
        except PermissionError:
            self.owner.deny()
        except Exception:
            if self.alive() and sequence == self.sequence and row in self.rows and not row["holder"].is_deleted:
                row["message"].set_text(L("無法載入；原選擇保留，請核對是否已變更。", "Unable to load; choice retained. Check for changed assignments."))
        finally:
            row["loading"] = False
            if self.alive() and sequence == self.sequence and row in self.rows and row["load"] and not row["load"].is_deleted:
                row["load"].set_enabled(not self.busy)
                self.changed()

    def intent(self):
        if not self.alive():
            raise ValueError("The coordination editor has closed.")
        result = []
        for row in self.rows:
            action = row["action"].value
            person = row["select"].value if row["select"] and action == "replace" else None
            if action not in {"keep", "replace", "vacant"} or (action == "replace" and not person):
                raise ValueError(L("請為每項安排明確選擇保留、替補或留空。", "Explicitly choose retain, replacement, or vacancy for every assignment."))
            result.append({**row["assignment"], "action": action, "replacementId": person})
        return result

    def set_busy(self, busy):
        self.busy = busy
        if not self.alive():
            return
        for row in self.rows:
            for control in (row["action"], row["select"], row["load"]):
                if control and not control.is_deleted:
                    control.set_enabled(not busy)

    async def review(self):
        if not self.alive() or self.owner.unresolved():
            return
        intent = self.intent()
        generation = self.intent_generation
        sequence = self.sequence
        try:
            reviewed = await run.io_bound(self.preview_loader, intent)
        except PermissionError:
            self.owner.deny()
            raise
        if not self.alive():
            return
        if generation != self.intent_generation or sequence != self.sequence:
            raise ValueError("Choices changed while reviewing; review the latest intent.")
        self.reviewed = reviewed
        self.summary.clear()
        with self.summary:
            ui.label(L("整組核對：尚未提交", "Full review: not submitted")).classes("font-semibold")
            for item in reviewed["assignments"]:
                after = item["afterName"] or L("明確空缺", "Explicit vacancy")
                post = business_label(parse_business_id(item['post']), item.get('postLabel'), item.get('postLabelZh'))
                ui.label(f"{date_range_text(item['date'], item['date'])} · {item['serviceStart']}–{item['serviceEnd']}\n"
                         f"{post} #{item['seatIndex']}").classes("whitespace-pre-line").style("overflow-wrap:anywhere")
                ui.label(f"{item['beforeName']} → {after} · v{item['version']} → v{item['resultVersion']}").style("overflow-wrap:anywhere")
            count = reviewed["changedPublications"]
            ui.label(L(f"確認後，申請與 {count} 份更表的修改會同時生效。",
                       "Confirmation approves the request and updates one roster." if count == 1
                       else f"Confirmation approves the request and updates {count} rosters.") if count
                     else L("確認後，原有當值不變。", "Confirmation keeps the existing duties."))
