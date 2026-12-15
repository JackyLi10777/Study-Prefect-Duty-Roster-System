"""Readable dates for people; stored dates and input values remain ISO dates."""
from datetime import date, datetime, timedelta, timezone

_MONTHS = ('January', 'February', 'March', 'April', 'May', 'June',
           'July', 'August', 'September', 'October', 'November', 'December')
_WEEKDAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')


def current_locale():
    # Reports and offline checks supply a language without starting the UI.
    from nicegui_app.ui.i18n import current_locale as ui_locale
    return ui_locale()


def _day(value):
    return date.fromisoformat(value) if isinstance(value, str) else value


def history_time_text(value, *, language=None, seconds=False):
    """Display stored UTC events in Hong Kong time, without ISO syntax noise."""
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    local = instant.astimezone(timezone(timedelta(hours=8)))
    clock = local.strftime('%H:%M:%S' if seconds else '%H:%M')
    return f'{date_range_text(local.date(), local.date(), language=language)} · {clock}'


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


def applicable_weekdays(start, end, profile):
    """Offer just the weekdays in the chosen range, respecting CP weekends."""
    if not start:
        return ()
    first, last = _day(start), _day(end or start)
    span = min(7, (last - first).days + 1)
    return tuple(name.upper() for i, name in enumerate(_WEEKDAYS)
                 if (profile == "cp" or i < 5) and (i - first.weekday()) % 7 < span)


def weekday_selection_text(values, *, language=None):
    """Summarise recurring weekdays without implying any unselected day."""
    english = (language or current_locale()) == 'en'
    codes = {name.upper(): index for index, name in enumerate(_WEEKDAYS)}
    days = sorted({codes[value if isinstance(value, str) else value.name] for value in values})
    if not days:
        return 'None' if english else '無'
    if len(days) == 1:
        return _WEEKDAYS[days[0]] if english else '星期' + '一二三四五六日'[days[0]]
    continuous = len(days) >= 3 and days[-1] - days[0] + 1 == len(days)
    if english:
        names = [_WEEKDAYS[index][:3] for index in days]
        return f'{names[0]}–{names[-1]}' if continuous else ', '.join(names)
    names = ['一二三四五六日'[index] for index in days]
    return '星期' + (f'{names[0]}至{names[-1]}' if continuous else '、'.join(names))


def weekday_text(day, *, language=None):
    return _WEEKDAYS[day.weekday()] if (language or current_locale()) == 'en' else '星期' + '一二三四五六日'[day.weekday()]


def date_selection_text(values, *, language=None, include_weekdays=True):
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
        if not include_weekdays or (last - first).days >= 7:
            return ''
        start_name = weekday_text(first, language=language)
        if first == last:
            return start_name
        if language == 'en':
            return start_name + '–' + _WEEKDAYS[last.weekday()]
        return start_name + '至' + '一二三四五六日'[last.weekday()]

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
