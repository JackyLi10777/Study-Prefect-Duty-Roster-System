"""English text for the Head to review, separate from in-app notices and email."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from roster_core.exchange_time import window
from nicegui_app.services.roster_presentation import RosterCellState

from nicegui_app.ui.date_display import date_range_text


def _period(days):
    """Dates printed on the attachment may be non-consecutive or cross a year."""
    spans = []
    start = last = days[0]
    for day in days[1:]:
        if day != last + timedelta(days=1):
            spans.append(date_range_text(start, last, language='en'))
            start = day
        last = day
    spans.append(date_range_text(start, last, language='en'))
    if len(spans) == 1:
        return spans[0]
    if days[0].year == days[-1].year:
        spans[:-1] = [s.removesuffix(f' {days[0].year}') for s in spans[:-1]]
        if days[0].month == days[-1].month:
            spans[:-1] = [s.split(' ', 1)[0] for s in spans[:-1]]
    return ', '.join(spans[:-1]) + ' and ' + spans[-1]


def publication_message(section, *, version, published_at, clock, head):
    """Share only the displayed duties. Head's deadline is always in Hong Kong."""
    reference = clock.utc_now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo('Asia/Hong_Kong'))
    days = tuple(day.duty_date for day in section.days)
    weekly = section.mode == 'weekly'
    valid_for = next_wording_check(reference)
    online = False
    # A week ending on Friday can have its final assignment on Wednesday.
    # Never advertise changes based on a hidden or closed row.
    last = max(((cell.duty_date, (cell.context or row.spec).service_time[0])
                for row in section.rows for cell in row.cells if cell.state is RosterCellState.ASSIGNED),
               default=None)
    changes = head and version == 1 and weekly and last is not None and last[0] > reference.date()
    if changes and not clock.policy.missing_for('exchange'):
        assignment = {'date': last[0].isoformat(), 'serviceStart': last[1]}
        remaining = (window([assignment], clock.policy, clock.utc_now)['finalCutoff'] - clock.utc_now).total_seconds()
        if remaining > 0:
            online = True
            valid_for = min(valid_for, remaining)
    message = group_message(days, version=version, published_at=published_at, reference=reference,
                            weekly=weekly, online=online, head=changes,
                            closed=all(day.state == 'day_closed' for day in section.days))
    return {**message, 'validFor': valid_for}


def group_message(days, *, version, published_at, reference, weekly, online, closed=False, head=True):
    """Use relative words only when true at both publication and handoff."""
    period = _period(days)
    today = reference.date() if reference else None
    if weekly and reference and published_at:
        published = published_at.replace(tzinfo=timezone.utc).astimezone(reference.tzinfo).date()
        monday = today - timedelta(days=today.weekday())
        if monday <= published <= today and days[0].weekday() == 0 and days[-1] == days[0] + timedelta(days=4):
            if days[0] == monday:
                period = 'this week'
            elif days[0] == monday + timedelta(days=7):
                period = 'next week'

    if version > 1:
        return {'text': f'This is the updated duty roster for {period}.'}
    opening = ('This is next week’s duty roster.' if period == 'next week'
               else f'This is the duty roster for {period}.')
    if closed:
        when = period if period in ('this week', 'next week') else f'on {period}' if len(days) == 1 else f'for {period}'
        return {'text': f'There are no duties {when}.'}
    if today and days[-1] < today:
        return {'text': opening}

    def note(instructions=''):
        paragraphs = [opening + ' Please check your duties carefully.', instructions, 'Thank you.']
        return '\n\n'.join(filter(None, paragraphs))

    if not head or not today or not weekly or days[-1] == today:
        return {'text': note()}

    # This is a deadline for asking the Head to arrange a change. An agreed
    # swap may still be reported afterwards. Online exchange windows are separate.
    saturday = days[0] - timedelta(days=days[0].weekday() + 2)
    deadline = datetime.combine(saturday, time(12), reference.tzinfo)
    contact = ''
    if reference < deadline:
        when = 'Saturday'
        if (saturday - today).days > 6:
            when += ' ' + date_range_text(saturday, saturday, language='en')
        contact = f'If you need any changes, please contact me before 12:00 noon on {when}. '
    lead = contact + 'After that, please ' if contact else 'If you need any changes, please '
    message = {'text': note(lead + 'arrange a swap with another available Study Prefect '
                                    'by private message and inform me afterwards.')}
    if online:
        message['online'] = note(contact + 'You can also request a swap on Service Weave.' if contact else
                                 'If you need any changes, please request a swap with another available '
                                 'Study Prefect on Service Weave.')
    return message


def next_wording_check(reference):
    """Seconds until the next local midnight or Saturday noon, whichever comes first."""
    if reference is None:
        return None
    if reference.weekday() == 5 and reference.hour < 12:
        boundary = reference.replace(hour=12, minute=0, second=0, microsecond=0)
    else:
        boundary = datetime.combine(reference.date() + timedelta(days=1), time(), reference.tzinfo)
    return (boundary - reference).total_seconds()
