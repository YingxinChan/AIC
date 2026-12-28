import asyncio

import pytest

from services import place_candidates as pc
from services import places_service as ps
from services.places_service import Place, PlacesUnavailable


def _place(pid, status="OPERATIONAL"):
    return Place(place_id=pid, name=pid.title(), address="x", lat=1.0, lng=2.0, business_status=status)


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(ps.settings, "google_places_api_key", "test-key")


def _fake_search(monkeypatch, by_keyword, calls=None):
    """Answer each search by a keyword in its query; a value that is an Exception is raised."""
    async def fake(query, *, lat, lng, radius_m=10000, limit=20):
        if calls is not None:
            calls.append((query, lat, lng, radius_m))
        for keyword, value in by_keyword.items():
            if keyword in query:
                if isinstance(value, Exception):
                    raise value
                return value
        return []
    monkeypatch.setattr(ps, "search_text", fake)


def _run(**kw):
    return asyncio.run(pc.build_candidates("London", 51.5, -0.12, **kw))


def test_merges_buckets_in_turn_and_removes_duplicates(monkeypatch):
    _fake_search(monkeypatch, {
        "attractions": [_place("a1"), _place("shared"), _place("a3")],
        "museums": [_place("m1"), _place("shared"), _place("m3")],
        "parks": [_place("p1")],
    })
    ids = [p.place_id for p in _run()]
    assert ids == ["a1", "m1", "p1", "shared", "a3", "m3"]  # one from each bucket per round, 'shared' once


def test_permanently_closed_places_are_dropped_but_temporarily_closed_are_kept(monkeypatch):
    _fake_search(monkeypatch, {"attractions": [
        _place("gone", "CLOSED_PERMANENTLY"), _place("paused", "CLOSED_TEMPORARILY"), _place("fine"),
    ]})
    assert [p.place_id for p in _run()] == ["paused", "fine"]


def test_result_is_capped(monkeypatch):
    _fake_search(monkeypatch, {"attractions": [_place(f"a{i}") for i in range(30)],
                               "museums": [_place(f"m{i}") for i in range(30)]})
    out = _run(max_candidates=10)
    assert len(out) == 10
    assert {p.place_id[0] for p in out} == {"a", "m"}  # neither bucket crowds the other out


def test_one_failed_search_does_not_lose_the_others(monkeypatch):
    _fake_search(monkeypatch, {"attractions": PlacesUnavailable("503"), "museums": [_place("m1")]})
    assert [p.place_id for p in _run()] == ["m1"]


def test_all_searches_failing_raises(monkeypatch):
    _fake_search(monkeypatch, {"attractions": PlacesUnavailable("x"), "museums": PlacesUnavailable("x"),
                               "parks": PlacesUnavailable("x"), "restaurants": PlacesUnavailable("x"),
                               "nightlife": PlacesUnavailable("x")})
    with pytest.raises(PlacesUnavailable):
        _run()


def test_no_results_is_an_empty_list_not_an_error(monkeypatch):
    _fake_search(monkeypatch, {})
    assert _run() == []


def test_no_key_or_no_city_raises_without_calling_google(monkeypatch):
    calls = []
    _fake_search(monkeypatch, {"attractions": [_place("a")]}, calls)
    monkeypatch.setattr(ps.settings, "google_places_api_key", "")
    with pytest.raises(PlacesUnavailable):
        _run()
    monkeypatch.setattr(ps.settings, "google_places_api_key", "test-key")
    with pytest.raises(PlacesUnavailable):
        asyncio.run(pc.build_candidates("", 51.5, -0.12))
    assert calls == []


def test_a_slow_search_hits_the_overall_timeout(monkeypatch):
    async def slow(query, **kw):
        await asyncio.sleep(5)
    monkeypatch.setattr(ps, "search_text", slow)
    monkeypatch.setattr(pc, "OVERALL_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(PlacesUnavailable, match="timed out"):
        _run()


def test_each_search_is_a_generic_type_search_around_the_trip_centre(monkeypatch):
    calls = []
    _fake_search(monkeypatch, {}, calls)
    _run()
    assert len(calls) == len(pc.SEARCHES) == 5
    assert all("London" in q and lat == 51.5 and lng == -0.12 and r == pc.SEARCH_RADIUS_METERS
               for q, lat, lng, r in calls)
