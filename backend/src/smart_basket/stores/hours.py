"""Ordinary weekly OSM hours for itineraries. Holiday exceptions need local confirmation."""

import re
from datetime import date

_DAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
_INTERVAL = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]|24):([0-5]\d)")


def _weekdays(selector: str) -> set[int] | None:
    days: set[int] = set()
    for token in selector.split(","):
        if token == "PH":
            continue
        start, _, end = token.partition("-")
        if start not in _DAYS or (end or start) not in _DAYS or token.endswith("-"):
            return None
        first = _DAYS.index(start)
        last = _DAYS.index(end or start)
        days.update((first + offset) % 7 for offset in range((last - first) % 7 + 1))
    return days


def weekly_hours(value: str | None, day: date | None) -> tuple[str, tuple[str, ...]]:
    """Return open intervals, closed, or unknown for unrecognized/ambiguous expressions.

    Only the usual weekly schedule is evaluated. PH rules alone cannot tell us whether
    the store normally opens. Midnight crossings contribute to both calendar days.
    """
    if not value or day is None:
        return "unknown", ()
    if value.strip() == "24/7":
        return "open", ("00:00–24:00",)
    if value.strip() in {"off", "closed"}:
        return "closed", ()
    weekday = day.weekday()
    hours: list[str] = []
    weekly = False
    explicit_closure = False
    for rule in value.split(";"):
        selector, _, times = rule.strip().partition(" ")
        days = _weekdays(selector)
        if days is None:
            return "unknown", ()
        if not days:
            continue
        if times.strip() in {"off", "closed"}:
            if weekday in days:
                explicit_closure = True
                hours.clear()
            continue
        weekly = True
        for interval in times.split(","):
            match = _INTERVAL.fullmatch(interval.strip())
            if match is None:
                return "unknown", ()
            h1, m1, h2, m2 = match.groups()
            start, end = f"{h1}:{m1}", f"{h2}:{m2}"
            if start == end or (h2 == "24" and m2 != "00"):
                return "unknown", ()
            if weekday in days:
                hours.append(f"{start}–{end if end > start else '24:00'}")
            if end < start and end != "00:00" and (weekday - 1) % 7 in days:
                hours.append(f"00:00–{end}")
    if hours:
        return "open", tuple(sorted(set(hours)))
    return ("closed" if weekly or explicit_closure else "unknown"), ()
