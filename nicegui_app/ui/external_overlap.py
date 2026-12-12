"""Exact Study and external intervals in the administrator's review."""
from nicegui import ui
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.reference_details import reference_details
from nicegui_app.ui.date_display import date_range_text


def clock(minute):
    return f"{minute // 60:02}:{minute % 60:02}"


def render_overlaps(rows):
    for row in rows:
        identity, seat, person, _, start, end = row["local"]
        day, business, number = seat
        with ui.column().classes("w-full gap-1 border-b py-2"):
            ui.label(f"{row['name']} · {date_range_text(day, day)}").classes("font-medium")
            post = business_label(business, row.get('postLabel'), row.get('postLabelZh'))
            ui.label(f"{post} #{number} · {row['room'] or '—'} · {clock(start)}–{clock(end)}").style("overflow-wrap:anywhere")
            references = [(L('導學風紀', 'Study Prefect'), person), (L('更表', 'Roster'), identity)]
            for kind, label in (("hard", L("外隊正式當值", "External hard duty")),
                                ("soft", L("外隊暫時保留", "External soft reservation"))):
                for item in row[kind]:
                    namespace, assignment, version, team, _, actual_date, start, end = item["assignment"]
                    overlap_start, overlap_end = item["minutes"]
                    other_date = date_range_text(actual_date, actual_date) + " · " if actual_date != day else ""
                    ui.label(f"{label} · {other_date}{clock(start)}–{clock(end)}").style("overflow-wrap:anywhere")
                    references.append((label, f"{team} · {namespace}/{assignment} v{version}"))
                    ui.label(L("重疊", "Overlap") + f" · {clock(overlap_start)}–{clock(overlap_end)}")
            if row["soft"]:
                ui.label(L("暫時保留只供協調，尚未成為正式佔用。", "Soft reservations are for coordination and are not effective duties.")).classes("text-sm")
            reference_details(*references)
