"""Is this place open when the activity is planned? (Pure logic — no network.)

Takes a Place from places_service and an activity's day + free-text time slot
and answers with one status. Google's opening periods are in the place's own
local time, and an activity's time slot is in the destination's local time, so
no time-zone conversion is needed as long as the trip is at the destination.
"""
import re
from dataclasses import dataclass
from datetime import date

from services.places_service import Place

# Statuses stored on an activity (see the activities.validation_status column).
VERIFIED = "verified"                      # exists, operating, open for the whole slot (or hours unknown)
PARTLY_OPEN = "partly_open"                # open for only part of the slot — fine, but worth showing
CLOSED_THAT_DAY = "closed_that_day"
CLOSED_AT_TIME = "closed_at_time"
PERMANENTLY_CLOSED = "permanently_closed"
TEMPORARILY_CLOSED = "temporarily_closed"
NOT_FOUND = "not_found"
UNCHECKED = "unchecked"                    # we couldn't ask (no key, API down, over quota)

# Statuses that mean "pick something else" rather than "show a note".
FAILING_STATUSES = frozenset({
    CLOSED_THAT_DAY, CLOSED_AT_TIME, PERMANENTLY_CLOSED, TEMPORARILY_CLOSED, NOT_FOUND,
})

_MINUTES_PER_DAY = 1440
_MINUTES_PER_WEEK = 7 * _MINUTES_PER_DAY
_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})")
_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass
class HoursCheck:
    status: str
    note: str = ""   # that day's hours as Google words them, e.g. "Monday: 9:00 AM – 5:00 PM"


def slot_minutes(time_slot: str) -> tuple[int, int] | None:
    """(start, end) in minutes from midnight, or None when the free-text slot
    can't be read reliably. A single time is treated as a one-hour visit. An end
    before the start is an overnight slot ("22:00 - 00:00", "23:00 - 01:00"): its end
    falls on the next day, as long as that makes a plausible visit of 8 hours or less;
    anything else (an end equal to the start, or a reversed range) is unreadable."""
    matches = _TIME_RE.findall(time_slot or "")
    if not matches:
        return None

    def to_minutes(pair):
        hour, minute = int(pair[0]), int(pair[1])
        return hour * 60 + minute if 0 <= hour <= 23 and 0 <= minute <= 59 else None

    start = to_minutes(matches[0])
    if start is None:
        return None
    if len(matches) == 1:
        return (start, start + 60)
    end = to_minutes(matches[1])
    if end is None or end == start:
        return None
    if end < start:
        end += _MINUTES_PER_DAY  # overnight: ends the next day
        if end - start > 8 * 60:
            return None
    return (start, end)


def _google_day(day: date) -> int:
    """Google numbers days 0=Sunday..6=Saturday; Python's weekday() is Monday=0."""
    return (day.weekday() + 1) % 7


def _point(moment: dict) -> int | None:
    try:
        return (int(moment["day"]) * _MINUTES_PER_DAY
                + int(moment.get("hour", 0)) * 60 + int(moment.get("minute", 0)))
    except (KeyError, TypeError, ValueError):
        return None


def _open_intervals(periods: tuple[dict, ...]) -> list[tuple[int, int]] | None:
    """Opening periods as (start, end) minutes within the week (Sunday 00:00 = 0),
    where end may run past the week boundary. None means open around the clock."""
    if len(periods) == 1 and periods[0].get("open") and not periods[0].get("close"):
        return None  # Google's encoding of "open 24/7"
    intervals = []
    for period in periods:
        start, end = _point(period.get("open") or {}), _point(period.get("close") or {})
        if start is None or end is None:
            continue
        if end <= start:
            end += _MINUTES_PER_WEEK  # closes after midnight on a later day / wraps the week
        intervals.append((start, end))
    return intervals


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def _day_note(place: Place, day: date) -> str:
    name = _DAY_NAMES[day.weekday()]
    for text in place.weekday_text:
        if text.startswith(name):
            return text
    return ""


def check_hours(place: Place, day: date, time_slot: str) -> HoursCheck:
    """Operating status and opening hours for `place` on `day` during `time_slot`."""
    if place.business_status == "CLOSED_PERMANENTLY":
        return HoursCheck(PERMANENTLY_CLOSED)
    if place.business_status == "CLOSED_TEMPORARILY":
        return HoursCheck(TEMPORARILY_CLOSED)

    note = _day_note(place, day)
    if place.periods is None:
        return HoursCheck(VERIFIED, note)  # exists and operating; Google has no hours to compare

    intervals = _open_intervals(place.periods)
    if intervals is None:
        return HoursCheck(VERIFIED, note or "Open 24 hours")

    day_start = _google_day(day) * _MINUTES_PER_DAY
    day_end = day_start + _MINUTES_PER_DAY
    # Intervals are laid out over one week; also test them shifted a week either
    # way so a Saturday-night opening that runs into Sunday morning is seen from
    # the Sunday side (and Sunday->Saturday wraps the other way).
    shifted = [(a + shift, b + shift) for a, b in intervals
               for shift in (-_MINUTES_PER_WEEK, 0, _MINUTES_PER_WEEK)]

    if not any(_overlap(day_start, day_end, a, b) for a, b in shifted):
        return HoursCheck(CLOSED_THAT_DAY, note)

    window = slot_minutes(time_slot)
    if window is None:
        return HoursCheck(VERIFIED, note)  # open that day; the slot is unreadable, so nothing more to compare

    slot_start, slot_end = day_start + window[0], day_start + window[1]
    covered = sum(_overlap(slot_start, slot_end, a, b) for a, b in shifted)
    if covered >= slot_end - slot_start:
        return HoursCheck(VERIFIED, note)
    if covered > 0:
        return HoursCheck(PARTLY_OPEN, note)
    return HoursCheck(CLOSED_AT_TIME, note)
