"""Places users add or edit by hand: looked up and flagged, never changed or removed."""
import asyncio
from datetime import timedelta

import pytest

from models.activity import Activity
from services import places_service, swap_service
from services.places_service import Place, PlacesUnavailable
from tests.conftest import _TestSessionLocal
from tests.test_itinerary import (
    TODAY, _create_trip, _get_activity_by_name, _get_activity_row, _seed_swap_activity, _swap_trip, _swap_url,
)

SAT, SUN = "2026-08-01", "2026-08-02"  # the default test trip's two days


def _place(pid, name, closed_days=(), lat=51.57, lng=-0.16):
    names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    text = [f"{names[d]}: " + ("Closed" if d in closed_days else "10:00 AM – 5:00 PM") for d in range(7)]
    return Place(
        place_id=pid, name=name, address=f"{name}, Google's address", lat=lat, lng=lng, business_status="OPERATIONAL",
        periods=tuple({"open": {"day": d, "hour": 10, "minute": 0}, "close": {"day": d, "hour": 17, "minute": 0}}
                      for d in range(7) if d not in closed_days),
        weekday_text=tuple(text[1:] + text[:1]),
    )


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr("services.itinerary_service.settings.anthropic_api_key", "")  # skip the tagging call
    monkeypatch.setattr(places_service.settings, "google_places_api_key", "k")


AT_SEEDED_PIN = {"lat": 51.5073, "lng": -0.1657}  # where _seed_swap_activity puts it


def _google(monkeypatch, result, calls=None):
    async def fake(query, *, lat, lng, radius_m=10000, limit=20):
        if calls is not None:
            calls.append(query)
        if isinstance(result, Exception):
            raise result
        return result(query) if callable(result) else result
    monkeypatch.setattr(places_service, "search_text", fake)


def _add(auth_client, name="Hampstead Heath", day=SAT, slot="11:00 - 13:00"):
    trip_id = _create_trip(auth_client)
    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/activities", json={
        "day_date": day, "time_slot": slot, "name": name, "location": "My own address, NW3",
        "lat": 51.56, "lng": -0.16, "type": "outdoor",
    })
    assert response.status_code == 200, response.text
    return trip_id, response.json()


def _find(body, name):
    return next(a for d in body["days"] for a in d["activities"] if a["name"] == name)


def _edit(auth_client, trip_id, activity_id, **patch):
    response = auth_client.patch(f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json=patch)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_added_place_that_google_confirms_is_recorded_but_keeps_exactly_what_the_user_typed(auth_client, monkeypatch):
    _google(monkeypatch, [_place("heath", "Hampstead Heath")])

    trip_id, body = _add(auth_client)

    saved = _get_activity_by_name(trip_id, "Hampstead Heath")
    assert (saved.place_id, saved.validation_status) == ("heath", "verified") and saved.validated_at is not None
    assert (saved.location, saved.lat, saved.lng) == ("My own address, NW3", 51.56, -0.16)  # not Google's
    assert _find(body, "Hampstead Heath")["validation_status"] == "verified"


def test_an_added_place_that_is_closed_then_stays_in_the_itinerary_and_is_flagged(auth_client, monkeypatch):
    _google(monkeypatch, [_place("heath", "Hampstead Heath", closed_days=(6,))])  # closed Saturdays

    trip_id, body = _add(auth_client)

    activity = _find(body, "Hampstead Heath")
    assert activity["validation_status"] in ("closed_that_day", "closed_at_time") and activity["validation_note"]
    assert (activity["location"], activity["lat"]) == ("My own address, NW3", 51.56)


def test_a_personal_item_google_cannot_match_is_added_with_no_flag(auth_client, monkeypatch):
    _google(monkeypatch, [_place("x", "Tower Bridge")])

    _, body = _add(auth_client, name="Lunch with Mia")

    activity = _find(body, "Lunch with Mia")
    assert (activity["place_id"], activity["validation_status"], activity["validation_note"]) == ("", "", "")


def test_google_being_down_never_blocks_adding_a_place(auth_client, monkeypatch):
    _google(monkeypatch, PlacesUnavailable("down"))
    _, body = _add(auth_client)
    assert _find(body, "Hampstead Heath")["validation_status"] == ""


def test_renaming_a_place_checks_the_new_one_and_keeps_the_users_text(auth_client, monkeypatch):
    _google(monkeypatch, lambda q: [_place("kenwood", "Kenwood House")] if "Kenwood" in q else [_place("heath", "Hampstead Heath")])
    trip_id, body = _add(auth_client)
    activity_id = _find(body, "Hampstead Heath")["id"]

    body = _edit(auth_client, trip_id, activity_id, name="Kenwood House", location="Kenwood, my edit", lat=51.57, lng=-0.17)

    edited = _find(body, "Kenwood House")
    assert (edited["place_id"], edited["validation_status"]) == ("kenwood", "verified")
    assert (edited["location"], edited["lat"], edited["lng"]) == ("Kenwood, my edit", 51.57, -0.17)


def test_renaming_to_something_google_cannot_match_clears_the_old_result(auth_client, monkeypatch):
    _google(monkeypatch, lambda q: [_place("heath", "Hampstead Heath")] if "Heath" in q else [])
    trip_id, body = _add(auth_client)
    activity_id = _find(body, "Hampstead Heath")["id"]

    body = _edit(auth_client, trip_id, activity_id, name="Mia's flat", location="Mia's, N1", lat=51.5, lng=-0.1)

    edited = _find(body, "Mia's flat")
    assert (edited["place_id"], edited["validation_status"], edited["validation_note"]) == ("", "", "")


def test_moving_a_place_to_a_day_it_is_closed_flags_it(auth_client, monkeypatch):
    _google(monkeypatch, [_place("heath", "Hampstead Heath", closed_days=(0,))])  # closed Sundays
    trip_id, body = _add(auth_client, day=SAT)
    activity = _find(body, "Hampstead Heath")
    assert activity["validation_status"] == "verified"

    body = _edit(auth_client, trip_id, activity["id"], day_date=SUN)

    assert _find(body, "Hampstead Heath")["validation_status"] in ("closed_that_day", "closed_at_time")


def test_moving_to_a_time_it_is_closed_flags_it(auth_client, monkeypatch):
    _google(monkeypatch, [_place("heath", "Hampstead Heath")])
    trip_id, body = _add(auth_client)
    activity_id = _find(body, "Hampstead Heath")["id"]

    body = _edit(auth_client, trip_id, activity_id, time_slot="20:00 - 22:00")

    assert _find(body, "Hampstead Heath")["validation_status"] == "closed_at_time"


def test_an_edit_that_changes_nothing_relevant_makes_no_google_request_and_keeps_the_result(auth_client, monkeypatch):
    calls = []
    _google(monkeypatch, [_place("heath", "Hampstead Heath")], calls)
    trip_id, body = _add(auth_client)
    activity_id = _find(body, "Hampstead Heath")["id"]
    calls.clear()

    body = _edit(auth_client, trip_id, activity_id, is_fixed=True)
    assert calls == []
    # The edit form resubmits the same name and location with the change; still nothing to re-check.
    body = _edit(auth_client, trip_id, activity_id, name="Hampstead Heath", location="My own address, NW3",
                 lat=51.56, lng=-0.16, time_slot="11:00 - 13:00")
    assert calls == []
    assert _find(body, "Hampstead Heath")["validation_status"] == "verified"


# --- retiming during a Google outage, and swapped activities ---------------------------

def test_retiming_while_google_is_down_clears_the_stale_result_but_remembers_which_place_it_is(auth_client, monkeypatch):
    _google(monkeypatch, [_place("heath", "Hampstead Heath")])
    trip_id, body = _add(auth_client)
    activity_id = _find(body, "Hampstead Heath")["id"]

    _google(monkeypatch, PlacesUnavailable("down"))
    _edit(auth_client, trip_id, activity_id, time_slot="14:00 - 16:00")

    saved = _get_activity_by_name(trip_id, "Hampstead Heath")
    assert saved.place_id == "heath"  # the place itself didn't change
    assert (saved.validation_status, saved.validation_note, saved.validated_at) == ("", "", None)  # but the old verdict was for the old time


def test_accepting_a_swap_makes_the_place_fields_describe_the_venue_the_card_now_shows(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(
        trip_id, place_id="hydepark", validation_status="closed_at_time", validation_note="was about the park",
        alternate_place_id="britishmuseum",
    )

    assert auth_client.post(_swap_url(trip_id, activity_id, "accept")).status_code == 200

    row = _get_activity_row(activity_id)
    assert row.place_id == "britishmuseum"
    assert (row.validation_status, row.validation_note, row.validated_at) == ("", "", None)


def test_moving_an_accepted_swap_to_a_day_its_new_venue_is_closed_flags_it(auth_client, monkeypatch):
    tomorrow = TODAY + timedelta(days=1)
    _google(monkeypatch, [_place("britishmuseum", "British Museum", closed_days=((tomorrow.weekday() + 1) % 7,), **AT_SEEDED_PIN)])
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status="accepted", alternate_place_id="britishmuseum")

    body = _edit(auth_client, trip_id, activity_id, day_date=tomorrow.isoformat())

    flagged = next(a for d in body["days"] for a in d["activities"] if a["id"] == activity_id)
    assert flagged["validation_status"] == "closed_that_day"
    row = _get_activity_row(activity_id)
    assert (row.name, row.is_swapped) == ("Hyde Park Walk", True)  # still the same swap, original plan intact


def test_moving_an_accepted_swap_to_a_day_its_venue_is_open_flags_nothing(auth_client, monkeypatch):
    _google(monkeypatch, [_place("britishmuseum", "British Museum", **AT_SEEDED_PIN)])
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status="accepted", alternate_place_id="britishmuseum")

    _edit(auth_client, trip_id, activity_id, day_date=(TODAY + timedelta(days=1)).isoformat())

    assert _get_activity_row(activity_id).validation_status == "verified"


def test_reverting_a_swap_clears_place_fields_that_described_the_alternate(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(
        trip_id, swap_status="accepted", alternate_place_id="britishmuseum", place_id="britishmuseum",
        validation_status="closed_that_day", validation_note="Monday: Closed",
    )

    async def revert():
        async with _TestSessionLocal() as db:
            activity = await db.get(Activity, activity_id)
            await swap_service.revert_activity(db, activity, "Weather cleared")

    asyncio.run(revert())

    row = _get_activity_row(activity_id)
    assert (row.place_id, row.validation_status, row.validation_note, row.validated_at) == ("", "", "", None)
    assert row.is_swapped is False  # no Google key in this test, so the original is simply left unchecked


def test_reverting_a_swap_checks_the_original_again_so_its_closed_warning_comes_back(auth_client, monkeypatch):
    # The original plan was a user-typed place that Google says is closed on this day.
    _google(monkeypatch, [_place("hydepark", "Hyde Park Walk", closed_days=tuple(range(7)), **AT_SEEDED_PIN)])
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status="accepted", alternate_place_id="britishmuseum", place_id="britishmuseum")

    async def revert():
        async with _TestSessionLocal() as db:
            activity = await db.get(Activity, activity_id)
            await swap_service.revert_activity(db, activity, "Weather cleared")

    asyncio.run(revert())

    row = _get_activity_row(activity_id)
    assert row.is_swapped is False
    assert (row.place_id, row.validation_status) == ("hydepark", "closed_that_day")


def test_suggest_again_is_refused_and_the_suggestion_dropped_when_the_venue_is_closed_at_the_new_time(auth_client, monkeypatch):
    # Rejected for the morning, moved to the evening, then "Suggest again": the museum has shut by then.
    _google(monkeypatch, [_place("britishmuseum", "British Museum", **AT_SEEDED_PIN)])
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status="rejected", time_slot="19:00 - 21:00")

    response = auth_client.post(_swap_url(trip_id, activity_id, "reopen"))

    assert response.status_code == 409 and "isn't open" in response.json()["detail"]
    row = _get_activity_row(activity_id)
    assert (row.swap_status, row.alternate_name) == ("", "")  # the stale suggestion is gone


def test_suggest_again_still_works_when_the_venue_is_open_at_the_current_time(auth_client, monkeypatch):
    _google(monkeypatch, [_place("britishmuseum", "British Museum")])
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status="rejected")

    assert auth_client.post(_swap_url(trip_id, activity_id, "reopen")).status_code == 200
    assert _get_activity_row(activity_id).swap_status == "pending"


def test_suggest_again_works_when_google_is_unavailable(auth_client, monkeypatch):
    _google(monkeypatch, PlacesUnavailable("down"))
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status="rejected")

    assert auth_client.post(_swap_url(trip_id, activity_id, "reopen")).status_code == 200
