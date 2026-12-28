from datetime import date

import pytest

from services import activity_validation as av
from services.places_service import Place

# 2026-12-27 is a Sunday; Google numbers days 0=Sunday .. 6=Saturday.
SUN, MON, TUE, FRI_, SAT = date(2026, 12, 27), date(2026, 12, 28), date(2026, 12, 29), date(2027, 1, 1), date(2026, 12, 26)


def _period(open_day, open_h, close_day, close_h, open_m=0, close_m=0):
    return {"open": {"day": open_day, "hour": open_h, "minute": open_m},
            "close": {"day": close_day, "hour": close_h, "minute": close_m}}


def _place(periods="museum", **kwargs):
    if periods == "museum":  # open 10:00-18:00 every day except Monday (day 1)
        periods = tuple(_period(d, 10, d, 18) for d in (0, 2, 3, 4, 5, 6))
    return Place(place_id="p1", name="Museum", address="1 High St", lat=51.5, lng=-0.1,
                 periods=periods, **kwargs)


@pytest.mark.parametrize("slot,expected", [
    ("09:00 - 11:00", (540, 660)),
    ("9:30-10:15", (570, 615)),
    ("Afternoon (14:00 - 17:00)", (840, 1020)),
    ("14:00", (840, 900)),             # a single time is a one-hour visit
    ("22:00 - 01:00", None),           # overnight / end before start is unreadable
    ("10:00 - 10:00", None),
    ("25:00 - 26:00", None),
    ("Morning", None),
    ("", None),
    (None, None),
])
def test_slot_minutes(slot, expected):
    assert av.slot_minutes(slot) == expected


@pytest.mark.parametrize("day,slot,expected", [
    (TUE, "10:00 - 12:00", av.VERIFIED),
    (TUE, "10:00 - 18:00", av.VERIFIED),          # exactly the opening hours
    (TUE, "09:00 - 11:00", av.PARTLY_OPEN),       # opens an hour into the slot
    (TUE, "17:00 - 19:00", av.PARTLY_OPEN),       # closes an hour into the slot
    (TUE, "18:30 - 20:00", av.CLOSED_AT_TIME),
    (TUE, "07:00 - 09:00", av.CLOSED_AT_TIME),
    (MON, "10:00 - 12:00", av.CLOSED_THAT_DAY),
    (SUN, "11:00 - 13:00", av.VERIFIED),
    (TUE, "14:00", av.VERIFIED),
    (TUE, "Morning", av.VERIFIED),                # open that day, slot unreadable: nothing to compare
    (MON, "Morning", av.CLOSED_THAT_DAY),         # but a closed day is still caught
])
def test_check_hours_against_regular_hours(day, slot, expected):
    assert av.check_hours(_place(), day, slot).status == expected


def test_overnight_opening_is_seen_from_both_sides_of_midnight():
    bar = _place(periods=(_period(5, 20, 6, 2),))  # Friday 20:00 -> Saturday 02:00
    assert av.check_hours(bar, FRI_, "21:00 - 23:00").status == av.VERIFIED
    assert av.check_hours(bar, SAT, "00:30 - 01:30").status == av.VERIFIED   # still the Friday session
    assert av.check_hours(bar, SAT, "03:00 - 04:00").status == av.CLOSED_AT_TIME
    assert av.check_hours(bar, TUE, "21:00 - 23:00").status == av.CLOSED_THAT_DAY


def test_opening_that_wraps_past_the_end_of_the_week():
    club = _place(periods=(_period(6, 22, 0, 3),))  # Saturday 22:00 -> Sunday 03:00
    assert av.check_hours(club, SUN, "01:00 - 02:00").status == av.VERIFIED
    assert av.check_hours(club, SAT, "23:00 - 23:59").status == av.VERIFIED


def test_closing_exactly_at_midnight():
    cafe = _place(periods=(_period(2, 18, 3, 0),))  # Tuesday 18:00 -> Wednesday 00:00
    assert av.check_hours(cafe, TUE, "22:00 - 23:30").status == av.VERIFIED


def test_open_around_the_clock():
    park = _place(periods=({"open": {"day": 0, "hour": 0, "minute": 0}},))
    result = av.check_hours(park, MON, "03:00 - 04:00")
    assert (result.status, result.note) == (av.VERIFIED, "Open 24 hours")


def test_place_with_no_hours_is_verified_not_failed():
    assert av.check_hours(_place(periods=None), MON, "10:00 - 12:00").status == av.VERIFIED


def test_business_status_beats_opening_hours():
    assert av.check_hours(_place(business_status="CLOSED_PERMANENTLY"), TUE, "10:00 - 12:00").status == av.PERMANENTLY_CLOSED
    assert av.check_hours(_place(business_status="CLOSED_TEMPORARILY"), TUE, "10:00 - 12:00").status == av.TEMPORARILY_CLOSED
    assert av.check_hours(_place(business_status="OPERATIONAL"), TUE, "10:00 - 12:00").status == av.VERIFIED
    assert av.check_hours(_place(business_status="SOMETHING_NEW"), TUE, "10:00 - 12:00").status == av.VERIFIED


def test_note_is_that_days_hours_in_googles_words():
    place = _place(weekday_text=("Monday: Closed", "Tuesday: 10:00 AM – 6:00 PM", "Sunday: 10:00 AM – 6:00 PM"))
    assert av.check_hours(place, TUE, "10:00 - 12:00").note == "Tuesday: 10:00 AM – 6:00 PM"
    assert av.check_hours(place, MON, "10:00 - 12:00").note == "Monday: Closed"
    assert av.check_hours(_place(), TUE, "10:00 - 12:00").note == ""


def test_malformed_periods_are_ignored_not_fatal():
    place = _place(periods=({"open": {"day": "x"}, "close": {}}, _period(2, 10, 2, 18)))
    assert av.check_hours(place, TUE, "10:00 - 12:00").status == av.VERIFIED


def test_failing_statuses_are_the_ones_that_should_trigger_a_re_pick():
    assert av.FAILING_STATUSES == {av.CLOSED_THAT_DAY, av.CLOSED_AT_TIME, av.PERMANENTLY_CLOSED,
                                   av.TEMPORARILY_CLOSED, av.NOT_FOUND}
    assert av.PARTLY_OPEN not in av.FAILING_STATUSES and av.UNCHECKED not in av.FAILING_STATUSES


# --- overnight slots ---------------------------------------------------------

@pytest.mark.parametrize("slot, expected", [
    ("22:00 - 00:00", (22 * 60, 24 * 60)),
    ("23:00 - 01:00", (23 * 60, 25 * 60)),
    ("10:00 - 12:00", (10 * 60, 12 * 60)),
    ("10:00 - 10:00", None),     # no length
    ("17:00 - 09:00", None),     # reversed, and far too long to be overnight
])
def test_slot_minutes_reads_overnight_slots(slot, expected):
    assert av.slot_minutes(slot) == expected


def test_an_overnight_slot_is_checked_against_the_opening_hours():
    day = date(2026, 8, 1)
    daytime_only = _place(periods=tuple(_period(d, 10, d, 17) for d in range(7)))
    assert av.check_hours(daytime_only, day, "22:00 - 00:00").status == av.CLOSED_AT_TIME
    assert av.check_hours(daytime_only, day, "23:00 - 01:00").status == av.CLOSED_AT_TIME
