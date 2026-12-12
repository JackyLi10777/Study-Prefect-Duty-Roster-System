"""Read-only arrangement differences between two validated publication snapshots."""
from roster_policy.configurable import row_for_seat


def arrangement(publication):
    people = {person.id: person for person in publication.plan.people}
    result = {}
    for cell in publication.plan.cells:
        row = row_for_seat(publication.plan.schedule, cell.key)
        person = people.get(cell.prefect_id)
        result[cell.key.value] = {
            'date': cell.key.duty_date.isoformat(), 'post': cell.key.business.value,
            'seatIndex': cell.key.seat_index,
            'state': ('withdrawn' if publication.status != 'published' and cell.state in {'assigned', 'vacant'} else cell.state),
            'personId': cell.prefect_id, 'name': cell.prefect_name,
            'className': person.class_name if person is not None else None,
            'room': row.room, 'start': row.service.start, 'end': row.service.end,
            **({'postLabel': row.business_name} if row.custom_display else {}),
        }
    return result


def compare_publications(before, after):
    """Callers supply authorized canonical snapshots; this is not a database reader."""
    if before.identity != after.identity:
        raise ValueError('Compare two revisions of the same publication.')
    left, right = arrangement(before), arrangement(after)
    changes = []
    for key in sorted(left.keys() | right.keys()):
        old, new = left.get(key), right.get(key)
        if old == new:
            continue
        kinds = []
        if old is None:
            kinds.append('added')
        elif new is None:
            kinds.append('removed')
        else:
            if old['state'] != new['state']:
                kinds.append('filled' if old['state'] == 'vacant' and new['state'] == 'assigned'
                    else 'vacant' if old['state'] == 'assigned' and new['state'] == 'vacant'
                    else 'cancelled' if new['state'] in {'day_closed', 'business_closed', 'unavailable', 'withdrawn'} else 'state')
            if old['personId'] != new['personId'] and old['state'] == new['state'] == 'assigned':
                kinds.append('person')
            if (old['name'], old['className']) != (new['name'], new['className']) and old['personId'] == new['personId']:
                kinds.append('personDetails')
            if old.get('postLabel') != new.get('postLabel'):
                kinds.append('postLabel')
            if old['room'] != new['room']:
                kinds.append('room')
            if (old['start'], old['end']) != (new['start'], new['end']):
                kinds.append('time')
        changes.append({'key': key, 'date': (new or old)['date'], 'post': (new or old)['post'],
            'seatIndex': (new or old)['seatIndex'], 'kinds': kinds, 'before': old, 'after': new})
    return {'scheduleId': before.identity.value, 'beforeVersion': before.version, 'afterVersion': after.version,
        'beforeStatus': before.status, 'afterStatus': after.status,
        'beforeReason': before.reason, 'afterReason': after.reason,
        'changedSeatCount': len(changes), 'changes': changes,
        'beforeDates': [day.isoformat() for day in before.plan.schedule.dates],
        'afterDates': [day.isoformat() for day in after.plan.schedule.dates]}
