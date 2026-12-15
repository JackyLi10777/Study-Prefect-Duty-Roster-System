"""Readable identity labels for already-authorized choices. Keys remain opaque."""
from collections import defaultdict

from nicegui_app.ui.roster_ui_common import L


def head_overlap_notice(periods):
    from nicegui_app.ui.date_display import date_range_text
    ranges = "\n".join(date_range_text(first, last) for first, last in periods)
    return L(f"Head 任期重疊\n{ranges}\n核實身份後可共同管理網站。",
             f"Overlapping Head terms\n{ranges}\nVerified Heads can share site management.")


def class_detail(class_name, form=None):
    if class_name and class_name.strip():
        return class_name.strip()
    return L(f"中 {form}", f"Form {form}") if form else ""


def person_label(name, detail="", *, match_code=None):
    if match_code:
        marker = L(f"同名 {match_code}", f"Same name {match_code}")
        detail = " · ".join(filter(None, (detail, marker)))
    return " · ".join(filter(None, (name, detail)))


def person_details(entries):
    """Add an ordinal only within a set of otherwise indistinguishable choices."""
    labels, peers = {}, defaultdict(list)
    for identity, name, detail in entries:
        labels[identity] = detail
        peers[name.casefold(), detail.casefold()].append(identity)
    for identities in peers.values():
        if len(identities) > 1:
            for number, identity in enumerate(sorted(identities), 1):
                marker = L(f"同名 {number:02d}", f"Same name {number:02d}")
                labels[identity] = " · ".join(filter(None, (labels[identity], marker)))
    return labels


def person_options(entries):
    entries = tuple(entries)
    details = person_details(entries)
    return {identity: person_label(name, details[identity]) for identity, name, _ in entries}


def directory_person_options(people):
    return person_options(
        (person["id"], person["nameZh"], " · ".join(filter(None, (person.get("className"), person.get("nameEn")))))
        for person in people
    )
