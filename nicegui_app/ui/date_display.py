"""Readable dates for people; stored dates and input values remain ISO dates."""
from datetime import date, datetime, timedelta, timezone

from nicegui_app.ui.i18n import current_locale

_MONTHS = ('January', 'February', 'March', 'April', 'May', 'June',
           'July', 'August', 'September', 'October', 'November', 'December')
_WEEKDAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')


def _day(value):
    return date.fromisoformat(value) if isinstance(value, str) else value


def history_time_text(value, *, language=None):
    """Display stored UTC events in Hong Kong time, without ISO syntax noise."""
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    local = instant.astimezone(timezone(timedelta(hours=8)))
    return f'{date_range_text(local.date(), local.date(), language=language)} · {local:%H:%M}'


def date_range_text(start, end, *, language=None):
    """An inclusive period, with the year once unless it crosses a year."""
    start, end = _day(start), _day(end)
    english = (language or current_locale()) == 'en'
    if english:
        first = f'{start.day} {_MONTHS[start.month - 1]} {start.year}'
        last = f'{end.day} {_MONTHS[end.month - 1]} {end.year}'
        if start == end:
            return first
        if start.year != end.year:
            return f'{first} – {last}'
        if start.month == end.month:
            return f'{start.day}–{last}'
        return f'{start.day} {_MONTHS[start.month - 1]} – {last}'
    first = f'{start.year}年{start.month}月{start.day}日'
    if start == end:
        return first
    last = (f'{end.year}年' if start.year != end.year else '')
    last += (f'{end.month}月' if (start.year, start.month) != (end.year, end.month) else '') + f'{end.day}日'
    return f'{first}至{last}'


def date_selection_text(values, *, language=None):
    """Group only adjacent selected dates; never fill an unselected gap."""
    days = sorted({_day(value) for value in values})
    if not days:
        return ''
    language = language or current_locale()
    spans = []
    start = previous = days[0]
    for day in days[1:]:
        if day != previous + timedelta(days=1):
            spans.append((start, previous))
            start = day
        previous = day
    spans.append((start, previous))

    def weekdays(first, last):
        # A multi-week run is not merely Monday to Friday.
        if (last - first).days >= 7:
            return ''
        if language == 'en':
            return _WEEKDAYS[first.weekday()] + (f'–{_WEEKDAYS[last.weekday()]}' if first != last else '')
        return '星期' + '一二三四五六日'[first.weekday()] + ('至' + '一二三四五六日'[last.weekday()] if first != last else '')

    if len(spans) == 1:
        first, last = spans[0]
        return '\n'.join(filter(None, (date_range_text(first, last, language=language), weekdays(first, last))))
    lines, year = [], None
    for first, last in spans:
        if first.year != year:
            year = first.year
            lines.append(str(year) if language == 'en' else f'{year}年')
        text = date_range_text(first, last, language=language)
        text = text.removesuffix(f' {year}') if language == 'en' else text.removeprefix(f'{year}年')
        weekday = weekdays(first, last)
        lines.append(f'{text} ({weekday})' if language == 'en' and weekday else
                     f'{text}（{weekday}）' if weekday else text)
    return '\n'.join(lines)
