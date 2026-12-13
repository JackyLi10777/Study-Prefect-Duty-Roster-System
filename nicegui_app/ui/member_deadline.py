"""Readable presentation of an already resolved instant, with no policy choices."""
from datetime import datetime


def readable_deadline(value: str, *, english: bool, zone: str | None = None) -> str:
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if english:
        month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[instant.month - 1]
        day = f"{instant.day} {month} {instant.year}"
    else:
        day = f"{instant.year}年{instant.month}月{instant.day}日"
    clock = instant.strftime("%H:%M:%S" if instant.second else "%H:%M")
    if zone and zone != "Asia/Hong_Kong":
        return f"{day} · {clock} · {zone}"
    return f"{day} · {clock}"
