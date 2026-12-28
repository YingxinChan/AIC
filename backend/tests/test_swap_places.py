import asyncio
from datetime import date

import pytest

from models.activity import Activity
from models.trip import Trip
from services import places_service, swap_places
from services.places_service import Place, PlacesUnavailable

SAT = date(2026, 8, 1)  # a Saturday


def _place(pid, name=None, closed_days=(), status="OPERATIONAL", hours=True):
    names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    text = [f"{names[d]}: " + ("Closed" if d in closed_days else "10:00 AM – 5:00 PM") for d in range(7)]
    periods = tuple(
        {"open": {"day": d, "hour": 10, "minute": 0}, "close": {"day": d, "hour": 17, "minute": 0}}
        for d in range(7) if d not in closed_days
    ) if hours else None
    return Place(place_id=pid, name=name or pid.title(), address=f"{pid} street", lat=51.5, lng=-0.1,
                 types=("museum",), business_status=status, periods=periods,
                 weekday_text=tuple(text[1:] + text[:1]) if hours else ())


def _activity(**kw):
    defaults = dict(id=1, trip_id=1, name="Hyde Park Walk", type="outdoor", time_slot="11:00 - 13:00",
                    location="Hyde Park", lat=51.5073, lng=-0.1657, day_date=SAT, place_id="")
    return Activity(**{**defaults, **kw})


def _trip(**kw):
    return Trip(**{**dict(id=1, user_id=1, name="T", destination="London"), **kw})


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(places_service.settings, "google_places_api_key", "k")


def _search(monkeypatch, by_keyword, calls=None):
    async def fake(query, *, lat, lng, radius_m=10000, limit=20):
        if calls is not None:
            calls.append((query, lat, lng, radius_m))
        for keyword, value in by_keyword.items():
            if keyword in query:
                if isinstance(value, Exception):
                    raise value
                return value
        return []
    monkeypatch.setattr(places_service, "search_text", fake)


def _fetch(activity=None, trip=None, **kw):
    return asyncio.run(swap_places.fetch_swap_candidates(activity or _activity(), trip or _trip(), **kw))


GOOD = {"museums": [_place("m1"), _place("m2")], "attractions": [_place("a1"), _place("a2")], "parks": [_place("p1")]}


def test_searches_are_around_the_original_activity_not_the_trip_centre(monkeypatch):
    calls = []
    _search(monkeypatch, GOOD, calls)
    _fetch()
    assert len(calls) == len(swap_places.SEARCHES) == 3
    assert all(lat == 51.5073 and lng == -0.1657 and r == swap_places.SEARCH_RADIUS_METERS and "London" in q
               for q, lat, lng, r in calls)


def test_returns_open_places_mixed_across_the_searches(monkeypatch):
    _search(monkeypatch, GOOD)
    assert [p.place_id for p in _fetch()] == ["m1", "a1", "p1", "m2", "a2"]


def test_places_closed_at_that_slot_are_left_out(monkeypatch):
    _search(monkeypatch, {"museums": [_place("shut_sat", closed_days=(6,)), _place("m2"), _place("m3")],
                          "attractions": [_place("a1")], "parks": []})
    ids = [p.place_id for p in _fetch()]
    assert "shut_sat" not in ids and ids == ["a1", "m2", "m3"]  # round 1 gives a1 (the museum is shut), then m2, m3


def test_a_place_closed_at_the_hour_but_open_that_day_is_left_out(monkeypatch):
    _search(monkeypatch, {"museums": [_place("m1"), _place("m2"), _place("m3"), _place("m4")]})
    assert len(_fetch(_activity(time_slot="20:00 - 22:00"))) == 0  # all close at 17:00, so too few remain


def test_permanently_closed_places_are_left_out_but_unknown_hours_are_kept(monkeypatch):
    _search(monkeypatch, {"museums": [_place("gone", status="CLOSED_PERMANENTLY"), _place("nohours", hours=False),
                                      _place("m2"), _place("m3")]})
    assert [p.place_id for p in _fetch()] == ["nohours", "m2", "m3"]


def test_already_planned_declined_and_original_places_are_left_out(monkeypatch):
    _search(monkeypatch, {"museums": [_place("x1", "British Museum"), _place("x2", "Tate Modern"),
                                      _place("x3", "Hyde Park Walk"), _place("own", "Original Venue"),
                                      _place("keep1", "Keep One"), _place("keep2", "Keep Two"), _place("keep3", "Keep Three")]})
    out = _fetch(_activity(place_id="own"), exclude_names=["british museum "], declined_names=["Tate  Modern"])
    assert [p.place_id for p in out] == ["keep1", "keep2", "keep3"]


def test_duplicates_across_searches_appear_once(monkeypatch):
    shared = _place("same")
    _search(monkeypatch, {"museums": [shared, _place("m2")], "attractions": [shared, _place("a2")], "parks": [_place("p1")]})
    ids = [p.place_id for p in _fetch()]
    assert ids.count("same") == 1 and ids == ["same", "p1", "m2", "a2"]


def test_the_list_is_capped(monkeypatch):
    _search(monkeypatch, {"museums": [_place(f"m{i}") for i in range(40)]})
    assert len(_fetch()) == swap_places.MAX_CANDIDATES


def test_too_few_open_places_means_no_shortlist(monkeypatch):
    _search(monkeypatch, {"museums": [_place("m1"), _place("m2")]})
    assert _fetch() == []


def test_one_failed_search_is_survived_but_all_failing_gives_nothing(monkeypatch):
    _search(monkeypatch, {"museums": PlacesUnavailable("x"), "attractions": [_place("a1"), _place("a2")], "parks": [_place("p1")]})
    assert len(_fetch()) == 3
    _search(monkeypatch, {"museums": PlacesUnavailable("x"), "attractions": PlacesUnavailable("x"), "parks": PlacesUnavailable("x")})
    assert _fetch() == []


def test_a_slow_search_gives_nothing_instead_of_hanging(monkeypatch):
    async def slow(query, **kw):
        await asyncio.sleep(5)
    monkeypatch.setattr(places_service, "search_text", slow)
    monkeypatch.setattr(swap_places, "TIMEOUT_SECONDS", 0.05)
    assert _fetch() == []


def test_no_key_unknown_location_or_no_destination_means_no_google_call(monkeypatch):
    calls = []
    _search(monkeypatch, GOOD, calls)
    assert _fetch(_activity(lat=0.0, lng=0.0)) == []
    assert _fetch(trip=_trip(destination="")) == []
    monkeypatch.setattr(places_service.settings, "google_places_api_key", "")
    assert _fetch() == []
    assert calls == []


def test_enrich_copies_the_real_place_over_claudes_guess_and_rejects_unlisted_ids():
    by_id = {"g1": _place("g1", "British Museum")}
    pick = {"name": "Claude's name", "location": "x", "lat": 1.0, "lng": 2.0, "type": "indoor", "categories": [], "place_id": "g1"}
    out = swap_places.enrich(pick, by_id)
    assert (out["name"], out["location"], out["lat"], out["lng"], out["place_id"], out["type"]) == \
        ("British Museum", "g1 street", 51.5, -0.1, "g1", "indoor")
    assert swap_places.enrich({**pick, "place_id": "nope"}, by_id) is None
    assert swap_places.enrich({**pick, "place_id": ""}, by_id) is None
    assert swap_places.enrich({k: v for k, v in pick.items() if k != "place_id"}, by_id) is None


def test_with_place_id_does_not_change_the_original_schema():
    from services.swap_service import ALTERNATE_ACTIVITY_SCHEMA as base
    out = swap_places.with_place_id(base)
    assert "place_id" in out["properties"] and "place_id" in out["required"]
    assert "place_id" not in base["properties"] and "place_id" not in base["required"]


def test_the_original_is_not_offered_back_under_a_slightly_different_name(monkeypatch):
    # An activity saved before place checking has no place id, and Google may spell its name differently.
    _search(monkeypatch, {"museums": [
        _place("bm", "The British Museum"), _place("tm", "Tate Modern"),
        _place("sm", "Science Museum"), _place("nhm", "Natural History Museum"),
    ]})
    got = _fetch(_activity(name="British Museum", place_id=""))
    assert [p.name for p in got] == ["Tate Modern", "Science Museum", "Natural History Museum"]


def test_a_declined_or_already_planned_place_is_skipped_even_when_spelled_differently(monkeypatch):
    _search(monkeypatch, {"museums": [
        _place("a", "The Science Museum"), _place("b", "Tate Modern"), _place("c", "Kew Gardens"),
        _place("d", "Borough Market"), _place("e", "Greenwich Park"), _place("f", "Barbican Centre"),
    ]})
    names = [p.name for p in _fetch(exclude_names=["Tate Modern"], declined_names=["Science Museum"])]
    assert "The Science Museum" not in names and "Tate Modern" not in names
    assert {"Kew Gardens", "Borough Market", "Greenwich Park", "Barbican Centre"} <= set(names)


def test_a_different_place_that_only_shares_a_word_with_the_original_is_still_offered(monkeypatch):
    _search(monkeypatch, {"museums": [
        _place("a", "Regent's Park"), _place("b", "Kew Gardens"), _place("c", "Borough Market"), _place("d", "Tate Modern"),
    ]})
    got = _fetch(_activity(name="Hyde Park", place_id=""))
    assert "Regent's Park" in [p.name for p in got]


def test_a_place_open_for_only_part_of_the_slot_is_not_offered(monkeypatch):
    # The activity runs 11:00 - 13:00; this museum closes at 12:00 every day.
    names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    early = Place(
        place_id="early", name="Early Closer", address="a", lat=51.5, lng=-0.1, types=("museum",),
        business_status="OPERATIONAL",
        periods=tuple({"open": {"day": d, "hour": 9, "minute": 0}, "close": {"day": d, "hour": 12, "minute": 0}} for d in range(7)),
        weekday_text=tuple(f"{n}: 9:00 AM – 12:00 PM" for n in (names[1:] + names[:1])),
    )
    _search(monkeypatch, {"museums": [early, _place("m2"), _place("m3")], "attractions": [_place("a1")], "parks": []})
    ids = [p.place_id for p in _fetch()]
    assert "early" not in ids and ids == ["a1", "m2", "m3"]
