"""Version-bound projection for the roster canvas; no database access or HTML data."""
from roster_policy.configurable import parse_business_id
from nicegui_app.ui.date_display import date_range_text
from nicegui.element import Element
from nicegui import ui
from pathlib import Path
from datetime import date
from collections import Counter
from roster_core.schedule_draft import draft_kind
from roster_core.dated_draft import WeeklyDraft
from nicegui_app.services.dated_document import ordered_roster_rows
from roster_policy.configurable import BusinessId, rows_by_seat
from nicegui_app.services.roster_presentation import (
    DAY_TEXT, DUTY_LOCATION_HEADING, draft_post_title, roster_location_label,
)

from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.candidate_labels import candidate_reason_labels
from nicegui_app.ui.person_labels import class_detail, person_details, person_label
from nicegui_app.ui.business_labels import business_label


def seat_id(key):
    return f"{key.duty_date.isoformat()}:{key.business.value}:{key.seat_index}"


def candidate_details(people):
    return person_details((person.id, person.name, class_detail(person.class_name, person.form)) for person in people)


def candidate_choices(draft, cell, candidates, *, details=None, ranking_evidence=()):
    """Project eligible choices from the same staged draft that the editor shows."""
    if details is None:
        candidates = tuple(candidates)
        details = candidate_details(candidates)
    from nicegui_app.ui.roster_rule_details import candidate_metric_text
    evidence = dict(ranking_evidence)
    choices = []
    for person in candidates:
        choice = {"id": person.id, "name": person.name, "detail": details[person.id]}
        history_text = candidate_metric_text(evidence.get(person.id, ()))
        if history_text:
            choice["historyRank"] = history_text
        choices.append(choice)
    if not choices or draft_kind(draft) != "weekly":
        return choices
    minutes = {key: row.service_minutes for key, row in rows_by_seat(draft.schedule).items()}
    counts, totals = Counter(), Counter()
    for seat in draft.cells:
        if seat.prefect_id is not None and seat.state == "assigned":
            counts[seat.prefect_id] += 1
            totals[seat.prefect_id] += minutes[seat.key]
    seat_minutes = minutes[cell.key]
    for choice in choices:
        person_id = choice["id"]
        count, total = counts[person_id], totals[person_id]
        extra = int(person_id != cell.prefect_id)
        choice["draftLoad"] = L(
            f"當值次數 {count} → {count + extra} · 服務分鐘 {total} → {total + extra * seat_minutes}",
            f"Duties {count} → {count + extra} · Service minutes {total} → {total + extra * seat_minutes}",
        )
    return choices


def valid_action(packet):
    if not isinstance(packet, dict) or set(packet) - {
            "action", "sequence", "generation", "version", "key", "person", "target", "locked", "operation", "end", "token"}:
        return False
    if type(packet.get("action")) is not str or packet["action"] not in {
            "candidates", "stage", "transfer", "closure", "adjust", "lock", "undo", "redo", "batch-preview", "batch-confirm", "open-seat", "review-version"}:
        return False
    if any(type(packet.get(name)) is not int or packet[name] < minimum
           for name, minimum in (("sequence", 1), ("generation", 0), ("version", 1))):
        return False
    if type(packet.get("key")) is not str or len(packet["key"]) > 160:
        return False
    if packet["action"] == "stage":
        return "person" in packet and (packet["person"] is None or
            (type(packet["person"]) is str and 0 < len(packet["person"]) <= 160))
    if packet["action"] == "transfer":
        return type(packet.get("target")) is str and 0 < len(packet["target"]) <= 160
    if packet["action"] == "lock":
        return type(packet.get("locked")) is bool
    if packet["action"] == "batch-preview":
        operation = packet.get("operation")
        return (type(operation) is str and operation in {"clear", "lock", "unlock", "paste"}
                and type(packet.get("end")) is str and 0 < len(packet["end"]) <= 160
                and (operation != "paste" or type(packet.get("target")) is str and 0 < len(packet["target"]) <= 160))
    if packet["action"] == "batch-confirm":
        return type(packet.get("token")) is str and len(packet["token"]) == 32
    return True


def draft_range_changes(draft, cells, start, end, operation, *, destination=None):
    """Resolve a rectangle in actual date and business/seat order on the server."""
    from roster_core.dated_draft import canonical_locks
    from nicegui_app.services.workflow_types import WorkflowError

    weekly = draft_kind(draft) == "weekly"
    days = draft.schedule.dates
    rows = tuple((row.business, row.seat_index) for row in ordered_roster_rows(draft))
    def coords(cell):
        return days.index(cell.key.duty_date), rows.index((cell.key.business, cell.key.seat_index))
    x1, y1 = coords(start)
    x2, y2 = coords(end)
    left, right = sorted((x1, x2))
    top, bottom = sorted((y1, y2))
    x0, y0 = coords(destination) if destination else (left, top)
    if x0 + right - left >= len(days) or y0 + bottom - top >= len(rows):
        raise WorkflowError("The copied range extends beyond this draft.")
    by_position = {(cell.key.duty_date, cell.key.business, cell.key.seat_index): cell for cell in cells.values()}
    contexts = rows_by_seat(draft.schedule)
    locks, changes, differences = set(draft.locks), {}, []
    people = {person.id: person for person in draft.people}
    details = candidate_details(draft.people)

    def assignee(cell):
        person = people.get(cell.prefect_id)
        return person_label(cell.prefect_name, details[person.id]) if person else cell.prefect_name
    skipped = 0
    for y in range(top, bottom + 1):
        for x in range(left, right + 1):
            source = by_position.get((days[x], *rows[y]))
            target = by_position.get((days[x0 + x - left], *rows[y0 + y - top]))
            if source is None:
                skipped += 1
                continue
            if target is None:
                raise WorkflowError("A selected seat no longer exists.")
            row = contexts[target.key]
            if source.state != "assigned":
                skipped += 1
                continue
            if operation == "paste":
                if target.state not in {"assigned", "vacant"} or target.key in locks:
                    raise WorkflowError("A receiving seat is closed or locked.")
                if target.prefect_id == source.prefect_id:
                    skipped += 1
                    continue
                changes[target.key] = source.prefect_id
            elif operation == "clear":
                if target.key in locks:
                    skipped += 1
                    continue
                changes[target.key] = None
            elif (target.key in locks) == (operation == "lock"):
                skipped += 1
                continue
            else:
                (locks.add if operation == "lock" else locks.remove)(target.key)
            title = draft_post_title(row, weekly=weekly)
            source_title = draft_post_title(contexts[source.key], weekly=weekly)
            person_label_text = assignee(target) if target.prefect_id else L("空缺", "Vacant")
            seat = L(f"{date_range_text(target.key.duty_date, target.key.duty_date)} · {title} · 第 {target.key.seat_index} 項",
                     f"{date_range_text(target.key.duty_date, target.key.duty_date)} · {title} · Duty {target.key.seat_index}")
            if operation in {"lock", "unlock"}:
                locked = L("已鎖定", "Locked")
                unlocked = L("未鎖定", "Unlocked")
                before, after = (unlocked, locked) if operation == "lock" else (locked, unlocked)
                seat = f"{seat} · {person_label_text}"
            else:
                before = person_label_text
                after = assignee(source) if operation == "paste" else L("空缺", "Vacant")
            differences.append({
                "id": seat_id(target.key),
                "seat": seat,
                "before": before, "after": after,
                "source": (L(f"{date_range_text(source.key.duty_date, source.key.duty_date)} · {source_title} · 第 {source.key.seat_index} 項",
                             f"{date_range_text(source.key.duty_date, source.key.duty_date)} · {source_title} · Duty {source.key.seat_index}")
                           if operation == "paste" else ""),
            })
    return changes, canonical_locks(tuple(locks)), differences, skipped


def workspace_model(draft, *, version, generation=0, pending=(), editable=False, busy=False):
    weekly = draft_kind(draft) == "weekly"
    numbered = {} if weekly else Counter(row.business for row in draft.schedule.rows)

    def row_context(row):
        title = draft_post_title(row, weekly=weekly)
        label = roster_location_label(row.business, row.business_name, row.room,
                                      custom_display=row.custom_display, weekly=weekly)
        if numbered.get(row.business, 0) > 1:
            label += f" · Seat {row.seat_index}"
        return {"title": title, "displayLabel": label, "room": row.room or "", "seat": row.seat_index,
                "time": f"{row.service.start}–{row.service.end}"}

    rows = []
    for row in ordered_roster_rows(draft):
        context = row_context(row)
        rows.append({"id": f"{row.business.value}:{row.seat_index}", "business": row.business.value,
                     "businessTitle": context["title"], **context,
                     **({"customDisplay": True} if row.custom_display else {})})
    model = {"version": version, "generation": generation, "editable": editable, "busy": busy,
            "days": [{"id": day.isoformat(), "label": f"{day.day}/{day.month}", "name": DAY_TEXT[day.weekday()][1].title(),
                      "displayDate": date_range_text(day, day)}
                     for day in draft.schedule.dates], "rows": rows,
            "cells": [{"id": seat_id(cell.key), "day": cell.key.duty_date.isoformat(),
                       "row": f"{cell.key.business.value}:{cell.key.seat_index}", "state": cell.state,
                       "person": cell.prefect_id, "name": cell.prefect_name or "", "pending": cell.key in pending,
                       "occupancyException": any(grant.anchor.seat == cell.key for grant in draft.occupancy_exceptions),
                       "assignmentException": any(grant.anchor.seat == cell.key for grant in draft.assignment_exceptions),
                       "locked": cell.key in draft.locks}
                      for cell in draft.cells]}
    if editable and isinstance(draft, WeeklyDraft):
        from roster_core.assist_seats import plan_policy
        for cell, projection in zip(draft.cells, model["cells"], strict=True):
            if cell.state != "vacant":
                continue
            policy = plan_policy(draft, cell.key.duty_date)
            if policy.requires_manual_assignment(cell.key.business, cell.key.duty_date.weekday()):
                projection["manualAssignment"] = True
            elif policy.fixed_candidates(cell.key):
                projection["fixedAssignment"] = True
            elif policy.ordered_allocation(cell.key) is not None:
                projection["rotationAssignment"] = True
    if getattr(draft, 'effective_policies', ()):
        contexts = rows_by_seat(draft.schedule)
        by_id = {cell['id']: cell for cell in model['cells']}
        for row in rows:
            for day in draft.schedule.dates:
                key = f"{day.isoformat()}:{row['id']}"
                cell = by_id.get(key)
                if cell is None:
                    model['cells'].append({'id': key, 'day': day.isoformat(), 'row': row['id'],
                        'state': 'not_applicable', 'person': None, 'name': '', 'pending': False,
                        'locked': False, 'occupancyException': False, 'assignmentException': False})
            actual = [seat for seat in draft.cells if f'{seat.key.business.value}:{seat.key.seat_index}' == row['id']]
            for seat in actual:
                context = row_context(contexts[seat.key])
                by_id[seat_id(seat.key)]['context'] = context
                if any(context[field] != row[field] for field in ('displayLabel', 'time')):
                    row['variableContext'] = True
    return model


def with_period_heading(model):
    """An adjacent date and version heading already identifies this roster."""
    rows = {row['id']: row for row in model['rows']}
    times = {(cell.get('context') or rows[cell['row']])['time'] for cell in model['cells']
             if cell['state'] != 'not_applicable'}
    if len(times) == 1:
        model['sharedServiceTime'] = next(iter(times))
    model['showVersion'] = False
    return model


def reader_workspace_model(roster):
    """Reuse the date-keyed renderer with only the granted reader projection."""
    if set(roster) != {'id', 'version', 'status', 'mode', 'title', 'weekStart', 'days', 'rows'} or roster['status'] != 'published':
        raise ValueError('Only an explicit current published-roster projection can be rendered.')
    days, rows, cells = [], [], []
    numbered = Counter(row['business'] for row in roster['rows']) if roster['mode'] != 'weekly' else {}
    for value in roster['days']:
        day = date.fromisoformat(value)
        days.append({'id': value, 'label': f'{day.day}/{day.month}', 'name': DAY_TEXT[day.weekday()][1].title()})
    for row in roster['rows']:
        if set(row) != {'label', 'business', 'seatIndex', 'room', 'serviceStart', 'serviceEnd', 'cells'}:
            raise ValueError('Unexpected reader row fields.')
        key = f"{row['business']}:{row['seatIndex']}"
        label = row['label'] + (f" · Seat {row['seatIndex']}" if numbered.get(row['business'], 0) > 1 else "")
        rows.append({'id': key, 'title': row['label'], 'displayLabel': label, 'room': row['room'] or '', 'seat': row['seatIndex'],
                     'time': row['serviceStart'] + '–' + row['serviceEnd']})
        for cell in row['cells']:
            if set(cell) - {'date', 'state', 'name', 'className', 'context'} or not {'date', 'state', 'name', 'className'} <= set(cell) or cell['date'] not in roster['days']:
                raise ValueError('Unexpected reader cell fields.')
            cells.append({'id': cell['date'] + ':' + key, 'day': cell['date'], 'row': key,
                          'state': 'business_closed' if cell['state'] == 'room_closed' else cell['state'],
                          'name': cell['name'] or '', 'className': cell['className'] or ''})
            if 'context' in cell:
                context = cell['context']
                if set(context) != {'label', 'room', 'serviceStart', 'serviceEnd'}:
                    raise ValueError('Unexpected reader context fields.')
                label = context['label'] + (f" · Seat {row['seatIndex']}" if numbered.get(row['business'], 0) > 1 else '')
                cells[-1]['context'] = {'title': context['label'], 'displayLabel': label,
                    'room': context['room'] or '', 'seat': row['seatIndex'],
                    'time': context['serviceStart'] + '–' + context['serviceEnd']}
                if any(cells[-1]['context'][field] != rows[-1][field] for field in ('displayLabel', 'time')):
                    rows[-1]['variableContext'] = True
                    rows[-1]['businessTitle'] = business_label(parse_business_id(row['business']), row['label'])
    return {'version': roster['version'], 'generation': roster['version'], 'editable': False, 'readOnly': True,
            'busy': False, 'days': days, 'rows': rows, 'cells': cells}


def published_started_seats(plan, *, checked_at=None):
    """Use each published duty's actual start, including timetable exceptions."""
    from datetime import datetime, time, timezone
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("Asia/Hong_Kong")
    now = datetime.now(zone) if checked_at is None else checked_at.replace(tzinfo=timezone.utc).astimezone(zone)
    return {seat_id(key) for key, row in rows_by_seat(plan.schedule).items()
            if datetime.combine(key.duty_date, time.fromisoformat(row.service.start), zone) <= now}


def published_open_seat_actions(plan, *, started=None):
    """Expose only the individual closures and the vacancies reopened by Head."""
    if started is None:
        started = published_started_seats(plan)
    opened = frozenset(plan.exceptions.reopened)
    return {
        seat_id(cell.key): "reopen" if cell.state != "vacant" else "assign"
        for cell in plan.cells
        if (cell.state in {"business_closed", "unavailable"} or (cell.state == "vacant" and cell.key in opened))
        and cell.key not in plan.locks
        and seat_id(cell.key) not in started
    }


class RosterWorkspace(Element, component="roster_workspace.js"):
    def __init__(self, model, *, on_action, eligibility_links=(), reader_today=None):
        ui.add_css(Path(__file__).with_suffix(".css").read_text(encoding="utf-8"))
        super().__init__()
        self._props["eligibilityLinks"] = list(eligibility_links)
        if reader_today is not None:
            self._props["readerToday"] = reader_today
        self._props.update(model=model, labels={
            "serviceTime": "Service time",
            "week": L("整週概覽", "Period overview"), "day": L("按日閱表" if model.get("readOnly") else "按日操作", "Daily view"),
            "post": DUTY_LOCATION_HEADING, "edit": L("調整安排", "Edit assignment"),
            "close": L("關閉編輯", "Close editor"), "search": L("搜尋人員與資格", "Search people and eligibility"),
            "loading": L("正在取得合資格人員…", "Loading eligible people…"),
            "empty": L("暫無合資格人選。可查看原因，或先留空缺。", "There are no eligible prefects. Check why or leave the duty vacant."),
            "noMatch": L("找不到相符的風紀。", "No matching prefects."),
            "clearSearch": L("清除搜尋", "Clear search"),
            "ranking": L("適用規則", "Applicable rules"),
            "rankingHint": L("人選及排序依據按目前資料核對。生成時亦會考慮整份更表的其他安排。",
                             "Candidate details use current information. Generation also considers other assignments in the roster."),
            "draftLoadScope": L("本週草稿 · 目前 → 選入後（包括未儲存安排）",
                                "This week's draft · now → if selected (includes unsaved edits)"),
            "vacant": "Vacant", "manualAssignment": "Select a prefect", "fixedAssignment": "Review fixed duty",
            "rotationAssignment": "Review rotation",
            "day_closed": "Closed all day",
            "business_closed": "Closed", "unavailable": "Unavailable",
            "clear": L("設為空缺", "Leave vacant"), "move": L("移動／互調", "Move / swap"),
            "moveHint": L("選另一個格子。已有當值人選便互調，空缺便移動。可切換日期。",
                          "Choose another cell. Swap two assignments or move one to a vacancy. Change dates if needed."),
            "moveSource": L("原當值安排", "Original assignment"),
            "moveTarget": L("可選作核對", "Select for review"),
            "dropHere": L("放下以核對", "Drop to review"),
            "moveCancelled": L("已取消選取，當值安排未改。", "Selection cancelled. Duties are unchanged."),
            "moveUnavailable": L("請選另一項未鎖定的當值安排或空缺。", "Choose another unlocked assignment or vacancy."),
            "cancelMove": L("取消移動", "Cancel move"), "pending": "Unsaved",
            "swapHandle": L("拖曳或點選以預覽互調", "Drag or select to preview a swap"),
            "swapSelect": L("選為互調來源", "Select swap source"),
            "swapHint": L("點選另一項當值或拖曳人選，然後核對互調。可切換日期或整週概覽。",
                          "Select or drop on another seat to review the swap. Change date or use Period overview as needed."),
            "cancelSwap": L("取消選取", "Cancel selection"),
            "swapUnavailable": L("請選另一位風紀尚未鎖定的當值。", "Choose a different member's assigned, unlocked duty."),
            "local": L("選擇尚未儲存。", "Choices are not saved yet."),
            "adjust": L("調整當值", "Adjust duty"), "closure": L("停開／重新開放", "Closure / reopen"),
            "draftChanged": L("草稿已有更新。請先核對新版，再選人。", "This draft changed. Review the latest version before choosing a prefect."),
            "reviewVersion": L("核對最新草稿", "Review latest draft"),
            "selected": L("目前安排", "Current assignment"), "retry": L("重新載入候選人", "Reload candidates"),
            "busy": L("正在核對修改…", "Checking changes…"),
            "excluded": L("為何其他人不可選", "Why others cannot be selected"),
            "eligibilityHint": L("請假或可當值日須由有權人士處理。可保留草稿，再重新載入人選。", "Leave or availability changes need an authorised person. Your draft stays here while you reload candidates."),
            "eligibilityNewTab": L("在新分頁核對，返回後重新載入人選", "Review in a new tab. Candidates reload when you return."),
            "more": L("顯示更多", "Show more"),
            "reasons": candidate_reason_labels(),
            "lock": L("鎖定安排", "Lock assignment"), "unlock": L("解除鎖定", "Unlock assignment"),
            "locked": "Locked",
            "occupancyException": "Admin conflict exception",
            "assignmentException": "Admin rule exception",
            "lockHint": L("重新生成會保留這個安排。要替換或停開，請先解除鎖定。", "Regeneration keeps this assignment. Unlock it before replacing or closing the seat."),
            "publishedLockHint": L("這項當值已鎖定，暫不能互調或代崗。", "This duty is locked. It cannot be swapped or covered."),
            "openPublishedSeat": L("重新開放崗位", "Reopen duty post"),
            "fillPublishedSeat": L("安排當值", "Assign duty"),
            "dutyStarted": L("當值已開始，不能再登記調更。", "This duty has started. It is too late to record a change."),
            "publishedClosedHint": L("這個崗位當日停開。", "This post is closed on that day."),
            "viewFilters": L("顯示日期／崗位", "Show dates and posts"),
            "resetFilters": L("恢復全部", "Show all"),
            "displayDates": L("顯示日期", "Dates shown"),
            "displayPosts": L("顯示崗位", "Posts shown"),
            "compactRows": L("縮小表格間距", "Compact cells"),
            "filterNote": L("至少保留一個日期和崗位。發布、匯出和缺額核對仍使用全表。",
                            "Keep at least one date and one post visible. Publication, export and vacancy checks still use the full roster."),
            "rangeUnfilter": L("恢復全部日期和崗位後，才可選取範圍及批次修改。",
                               "Show all dates and posts to select a range or make batch changes."),
            "allVacancies": L("全表空缺", "Vacancies in full roster"),
            "rangeSelect": L("選取範圍", "Select range"), "rangeCancel": L("取消範圍選取", "Cancel range selection"),
            "rangeStart": L("點選起點，或用方向鍵移到起點後按空白鍵。Enter 可編輯單格。",
                            "Tap the first seat, or move to it and press Space. Enter edits a single seat."),
            "rangeEnd": L("點選終點，或用 Shift 加方向鍵延伸。", "Tap or press Space on the last seat, or extend with Shift and the arrow keys."),
            "rangeSelected": L("已選格子", "Selected cells"), "rangeAnchor": L("範圍起點", "Range start"),
            "rangeTip": L("方向鍵移動，Shift 加方向鍵或點按延伸；Enter 編輯單格。", "Use arrow keys to move, Shift with arrows or click to extend, and Enter to edit a seat."),
            "batchClear": L("預覽清空", "Review clearing"), "batchLock": L("預覽鎖定", "Review locking"),
            "batchUnlock": L("預覽解除鎖定", "Review unlocking"),
            "batchCopy": L("複製人選", "Copy assignees"), "batchPaste": L("預覽貼到此格", "Review paste here"),
            "batchCopied": L("已複製人選。點選貼上起點或在該格按空白鍵；空白來源會略過。",
                             "Assignees copied. Tap the paste starting seat or press Space on it. Empty source cells are skipped."),
            "batchDestinationSeat": L("貼上起點", "Paste starts here"),
            "batchPreview": L("核對草稿修改", "Review draft changes"),
            "batchSkipped": L("沒有改動的格子", "Unchanged cells"),
            "batchApply": L("套用到草稿", "Apply to draft"),
            "batchApplied": L("已暫存整批修改，可一次撤銷。", "Batch staged. Undo reverses it in one step."),
            "batchCancel": L("返回編輯", "Return to editing"),
            "batchSource": L("來自", "From"),
            "batchStale": L("草稿有更新，請重新選取及預覽。", "The draft changed. Select the range and preview it again."),
        })
        self.on("workspace-action", on_action)

    def present(self, model):
        self._props["model"] = model
        self.update()

    def candidates(self, sequence, generation, key, people=None, error="", excluded=None, rules=None, *, stale=False):
        self.run_method("receiveCandidates", sequence, generation, key, people or [], error, excluded or [], rules, stale)

    def batch_preview(self, sequence, version, generation, token, differences, skipped):
        self.run_method("receiveBatch", sequence, version, generation, token, differences, skipped)

    def settle(self, sequence, error=""):
        self.run_method("settle", sequence, error)
