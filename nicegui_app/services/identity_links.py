"""Reviewed merge links are attribution evidence, never authentication aliases."""
from sqlalchemy import select
from nicegui_app.persistence.models import PersonMergeRecord
from nicegui_app.services.workflow_types import WorkflowConflictError


def display_target(session, identity):
    """Follow reviewed links for display only; never resolve login authority here."""
    from nicegui_app.persistence.models import PersonRecord
    visited, current = set(), identity
    while True:
        if current in visited:
            raise WorkflowConflictError("Identity correction links need recovery review.")
        visited.add(current)
        row = session.get(PersonMergeRecord, current)
        if row is None or not row.active:
            person = session.get(PersonRecord, current)
            if person is None:
                raise WorkflowConflictError("The corrected display identity is missing.")
            return person
        current = row.target_id


def connected(session, source, target):
    from nicegui_app.services.member_security import digest
    rows = session.scalars(select(PersonMergeRecord).where(PersonMergeRecord.active.is_(True))
        .order_by(PersonMergeRecord.source_id)).all()
    people = {source, target}
    while True:
        extended = people | {person for row in rows if row.source_id in people or row.target_id in people
            for person in (row.source_id, row.target_id)}
        if extended == people:
            break
        people = extended
    return sorted(people), [{"source_id":row.source_id,"target_id":row.target_id,"active":row.active,
        "version":row.version,"command_id":row.command_id,"restorationDigest":digest(row.restoration),
        "afterFingerprint":row.after_fingerprint} for row in rows if row.source_id in people]


def add_resources(items, links, people, *, primary):
    from nicegui_app.services.identity_attribution import resource_key
    for row in links:
        if row["source_id"] == primary:
            continue  # The selected merge/separation action explicitly owns this link.
        items.append({"key":resource_key("merge_link",row["source_id"],row["source_id"]),
            "kind":"merge_link", "personId":row["source_id"], "reference":row["source_id"], "evidence":row,
            "choices":["KEEP_LINK", "DETACH_LINK", *["REPOINT:"+person for person in people
                if person not in {row["source_id"],row["target_id"]}]]})


def preview(links, items, choices, *, source, target, separating):
    graph = {row["source_id"]:row["target_id"] for row in links}
    if separating:
        graph.pop(source,None)
    else:
        graph[source] = target
    for item in items:
        if item["kind"] != "merge_link":
            continue
        chosen = choices[item["key"]]
        if chosen == "DETACH_LINK":
            graph.pop(item["reference"],None)
        elif chosen.startswith("REPOINT:"):
            graph[item["reference"]] = chosen.removeprefix("REPOINT:")
    blockers = set()
    for start in graph:
        visited, current = set(), start
        while current in graph:
            if current in visited:
                blockers.add("merge_link_cycle")
                break
            visited.add(current)
            current = graph[current]
    for item in items:
        chosen = choices[item["key"]]
        if item["kind"] == "membership" and item["personId"] in graph:
            active = chosen == "ACTIVATE" or chosen == "KEEP_STATE" and item["evidence"]["active"]
            if active:
                blockers.add("merged_membership_must_be_inactive")
        if item["kind"] == "mapping" and chosen in graph:
            blockers.add("mapping_requires_unmerged_person")
    return {"before":links, "after":[[source,graph[source]] for source in sorted(graph)], "blockers":sorted(blockers)}


def store(session, items, choices, *, command_id):
    for item in items:
        if item["kind"] != "merge_link" or choices[item["key"]] == "KEEP_LINK":
            continue
        row = session.get(PersonMergeRecord,item["reference"])
        if (row is None or not row.active or row.version != item["evidence"]["version"]
                or row.target_id != item["evidence"]["target_id"]):
            raise WorkflowConflictError("A related merge link changed; review the complete group again.")
        chosen = choices[item["key"]]
        if chosen == "DETACH_LINK":
            row.active = False
        else:
            row.target_id = chosen.removeprefix("REPOINT:")
        row.version += 1
        row.command_id = command_id
        # The prior restoration snapshot remains evidence. It cannot silently
        # restore today's changed group through the unallocated shortcut.
        row.after_fingerprint = "0"*64
