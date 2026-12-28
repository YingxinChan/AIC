import asyncio
from datetime import date

import pytest

from services import places_service
from services import place_check as pcheck
from services.places_service import Place, PlacesUnavailable

SAT = date(2026, 8, 1)  # a Saturday


def _place(pid, name, closed_days=()):
    names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    text = [f"{names[d]}: " + ("Closed" if d in closed_days else "10:00 AM – 5:00 PM") for d in range(7)]
    return Place(
        place_id=pid, name=name, address=f"{name} St", lat=51.56, lng=-0.16, business_status="OPERATIONAL",
        periods=tuple({"open": {"day": d, "hour": 10, "minute": 0}, "close": {"day": d, "hour": 17, "minute": 0}}
                      for d in range(7) if d not in closed_days),
        weekday_text=tuple(text[1:] + text[:1]),
    )


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(places_service.settings, "google_places_api_key", "k")


def _search(monkeypatch, result, calls=None):
    async def fake(query, *, lat, lng, radius_m=10000, limit=20):
        if calls is not None:
            calls.append((query, lat, lng, radius_m))
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(places_service, "search_text", fake)


def _check(name="Hampstead Heath", lat=51.56, lng=-0.16, slot="11:00 - 13:00", day=SAT):
    return asyncio.run(pcheck.check_activity(name, "London", lat, lng, day, slot))


def test_a_matching_open_place_is_recorded_as_verified(monkeypatch):
    calls = []
    _search(monkeypatch, [_place("heath", "Hampstead Heath")], calls)
    out = _check()
    assert (out["place_id"], out["validation_status"]) == ("heath", "verified")
    assert out["validation_note"] and out["validated_at"] is not None
    assert calls == [("Hampstead Heath London", 51.56, -0.16, pcheck.SEARCH_RADIUS_METERS)]


def test_a_matching_place_that_is_closed_then_is_recorded_as_a_problem(monkeypatch):
    _search(monkeypatch, [_place("heath", "Hampstead Heath", closed_days=(6,))])
    out = _check()
    assert out["validation_status"] in ("closed_that_day", "closed_at_time") and out["place_id"] == "heath"


def test_the_match_looks_past_an_unrelated_first_result(monkeypatch):
    _search(monkeypatch, [_place("x", "Tower Bridge"), _place("heath", "Hampstead Heath")])
    assert _check()["place_id"] == "heath"


def test_a_personal_item_google_cannot_match_is_left_unchecked_with_no_flag(monkeypatch):
    _search(monkeypatch, [_place("x", "Tower Bridge")])
    assert _check(name="Lunch with Mia") == pcheck.unchecked()


def test_no_results_means_unchecked(monkeypatch):
    _search(monkeypatch, [])
    assert _check() == pcheck.unchecked()


def test_google_failing_means_unchecked_and_never_raises(monkeypatch):
    _search(monkeypatch, PlacesUnavailable("down"))
    assert _check() == pcheck.unchecked()


def test_no_key_blank_name_or_unknown_pin_means_no_google_call(monkeypatch):
    calls = []
    _search(monkeypatch, [_place("heath", "Hampstead Heath")], calls)
    assert _check(name="  ") == pcheck.unchecked()
    assert _check(lat=0.0, lng=0.0) == pcheck.unchecked()
    monkeypatch.setattr(places_service.settings, "google_places_api_key", "")
    assert _check() == pcheck.unchecked()
    assert calls == []


def test_the_result_only_ever_contains_the_four_validation_fields(monkeypatch):
    """Whatever Google returns, the user's name, address and pin are never part of the result."""
    _search(monkeypatch, [_place("heath", "Hampstead Heath")])
    assert set(_check()) == {"place_id", "validation_status", "validation_note", "validated_at"}
    assert set(pcheck.unchecked()) == {"place_id", "validation_status", "validation_note", "validated_at"}


def test_a_different_place_with_a_similar_name_is_not_taken_for_the_one_the_user_added(monkeypatch):
    _search(monkeypatch, [_place("regents", "Regent's Park", closed_days=(6,))])
    assert _check(name="Hyde Park") == pcheck.unchecked()  # no false "closed" warning from the wrong park


def test_the_destination_name_does_not_count_as_a_match(monkeypatch):
    _search(monkeypatch, [_place("eye", "London Eye")])
    assert _check(name="Tower of London") == pcheck.unchecked()


def test_a_match_far_from_the_travellers_pin_is_another_branch_and_is_not_used(monkeypatch):
    far = Place(place_id="far", name="Pret A Manger", address="a", lat=51.9, lng=0.5, business_status="OPERATIONAL", periods=None)
    _search(monkeypatch, [far])
    assert _check("Pret A Manger")["validation_status"] == ""  # unchecked, silent: it isn't their branch


def test_the_branch_nearest_the_pin_is_the_one_checked(monkeypatch):
    far = Place(place_id="far", name="Pret A Manger", address="a", lat=51.9, lng=0.5, business_status="OPERATIONAL", periods=None)
    near = _place("near", "Pret A Manger")
    _search(monkeypatch, [far, near])
    assert _check("Pret A Manger")["place_id"] == "near"
