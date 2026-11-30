"""The journal's periods: 24 hours from 21:00 to 21:00 local time (the user, 2026-11-26: "raporty jednak generujemy
o 21:00, wtedy kiedy ruch się uspokoi"; until then 19:00 to 19:00, the user 2026-11-25).

A period is named by the local date it ends on: "2026-11-27" runs from 26.11 21:00 to 27.11 21:00. Periods up to
"2026-11-25" ran 19:00 to 19:00 (the reports written then keep those bounds); the first 21:00 period starts where the
last 19:00 one ended, so "2026-11-26" runs from 25.11 19:00 to 26.11 21:00 - 26 hours, once. Local time is the
computer's (the station is in Poland): on the days the clock changes a period has 23 or 25 hours, which the report
says. 21:00 (and 19:00) never falls into the changed hour, so the bounds are never ambiguous.
"""

from __future__ import annotations

import calendar
import time
from datetime import date, datetime, timedelta

REPORT_HOUR = 21
EARLIER_HOUR = 19  # the periods ending before HOUR_SWITCH_KEY
HOUR_SWITCH_KEY = "2026-11-26"  # the first period that ends at 21:00 (it starts at 19:00)
MONTHS_GENITIVE = ("stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca", "sierpnia", "września",
                   "października", "listopada", "grudnia")
MONTHS_NOMINATIVE = ("styczeń", "luty", "marzec", "kwiecień", "maj", "czerwiec", "lipiec", "sierpień", "wrzesień",
                     "październik", "listopad", "grudzień")


def _local_epoch(day: date, hour: int = REPORT_HOUR) -> float:
    # tm_isdst = -1: the C library decides summer or winter time for that wall-clock moment.
    return time.mktime((day.year, day.month, day.day, hour, 0, 0, 0, 0, -1))


def key_of(day: date) -> str:
    return day.isoformat()


def date_of(key: str) -> date:
    return date.fromisoformat(str(key)[:10])


def end_hour(key: str) -> int:
    """The hour the period ``key`` ends at: 21 (19 for the periods before the switch)."""
    return REPORT_HOUR if str(key)[:10] >= HOUR_SWITCH_KEY else EARLIER_HOUR


def bounds(key: str) -> tuple[float, float]:
    """(start, end) of the period as Unix times: from the end of the period before up to that day at 21:00."""
    day = date_of(key)
    before = day - timedelta(days=1)
    return _local_epoch(before, end_hour(key_of(before))), _local_epoch(day, end_hour(key))


def hours(key: str) -> float:
    start, end = bounds(key)
    return (end - start) / 3600.0


def key_at(moment: float) -> str:
    """The period a Unix time belongs to (21:00 itself opens the next period)."""
    key = key_of(datetime.fromtimestamp(float(moment)).date())
    if float(moment) >= bounds(key)[1]:
        key = shift(key, 1)
    return key


def last_closed_key(moment: float) -> str:
    """The newest period that has already ended at ``moment``."""
    return shift(key_at(moment), -1)


def shift(key: str, days: int) -> str:
    return key_of(date_of(key) + timedelta(days=days))


def month_of(key: str) -> str:
    return str(key)[:7]


def is_month_end(key: str) -> bool:
    day = date_of(key)
    return (day + timedelta(days=1)).month != day.month


def month_keys(month: str) -> list[str]:
    year, number = int(month[:4]), int(month[5:7])
    last = calendar.monthrange(year, number)[1]
    return [key_of(date(year, number, day)) for day in range(1, last + 1)]


def previous_month(month: str) -> str:
    year, number = int(month[:4]), int(month[5:7])
    return f"{year - 1}-12" if number == 1 else f"{year}-{number - 1:02d}"


def label(key: str) -> str:
    """The period for people: "26.11 21:00 – 27.11 21:00" (the switch: "25.11 19:00 – 26.11 21:00")."""
    day = date_of(key)
    before = day - timedelta(days=1)
    return (f"{before.day:02d}.{before.month:02d} {end_hour(key_of(before))}:00 – "
            f"{day.day:02d}.{day.month:02d} {end_hour(key)}:00")


def long_label(key: str) -> str:
    """ "25 listopada 2026" - the day the period ends."""
    day = date_of(key)
    return f"{day.day} {MONTHS_GENITIVE[day.month - 1]} {day.year}"


def month_label(month: str) -> str:
    return f"{MONTHS_NOMINATIVE[int(month[5:7]) - 1]} {month[:4]}"
