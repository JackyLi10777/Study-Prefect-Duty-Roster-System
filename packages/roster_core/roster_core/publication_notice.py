"""Member-visible publication changes, independent of delivery and authority."""
from .schedule_draft import draft_kind
from roster_policy.configurable import row_for_seat


NOTICE_KINDS = frozenset({'roster_published', 'roster_revised', 'roster_withdrawn', 'roster_republished'})
UNCHANGED = 'roster_unchanged'


def _cells(publication):
    plan = publication.plan
    people = {person.id: person for person in plan.people}
    result = {}
    for cell in plan.cells:
        row = row_for_seat(plan.schedule, cell.key)
        person = people[cell.prefect_id] if cell.prefect_id else None
        result[cell.key.value] = (cell.prefect_id, cell.state,
            person.name if person else None, person.class_name if person else None,
            row.room, row.service.start, row.service.end)
    return result


def notice_change(previous, value):
    """Return the event kind and exact affected owners, without private reasons.

    A new immutable revision alone is insufficient: consent/continuity markers,
    decision reasons and audit timestamps do not change the displayed roster.
    """
    after = _cells(value)
    before = _cells(previous) if previous is not None else {}
    if previous is None:
        kind, changed = 'roster_published', set(after)
    elif value.status == 'withdrawn':
        kind, changed = 'roster_withdrawn', set(before)
    elif previous.status == 'withdrawn':
        kind, changed = 'roster_republished', set(after)
    else:
        changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
        if draft_kind(previous.plan) != draft_kind(value.plan):
            changed = before.keys() | after.keys()
        kind = 'roster_revised' if changed else UNCHANGED
    affected = {facts[0] for cells in (before, after) for key, facts in cells.items()
                if key in changed and facts[0] is not None}
    return kind, tuple(sorted(affected))


def announces_to_team(kind, mode, *, has_affected, announcement_audience='team', notify_non_assignment_revisions=True):
    return mode == 'weekly' and (kind == 'roster_withdrawn'
            or kind in ('roster_published', 'roster_republished') and announcement_audience == 'team'
            or kind == 'roster_revised' and not has_affected and notify_non_assignment_revisions)


def notice_recipients(kind, mode, eligible_members, affected_people, *,
                      announcement_audience='team', notify_non_assignment_revisions=True):
    """Use existing regular-roster readership; other modes disclose own changes.

    Removed assignees retain their private notice even after their membership
    ends. No login account, Head grant or external destination is invented.
    """
    if kind not in NOTICE_KINDS | {UNCHANGED} or mode not in {'weekly', 'cp', 'custom'}:
        raise ValueError('Unsupported publication notice kind or mode.')
    affected = set(affected_people)
    if kind == UNCHANGED:
        return ()
    if announces_to_team(kind, mode, has_affected=bool(affected), announcement_audience=announcement_audience,
                         notify_non_assignment_revisions=notify_non_assignment_revisions):
        affected.update(eligible_members)
    return tuple(sorted(affected))
