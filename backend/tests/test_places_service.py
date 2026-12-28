import asyncio
import json

import httpx
import pytest

from services import places_service as ps


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(ps.settings, "google_places_api_key", "test-key-123")
    monkeypatch.setattr(ps, "RETRY_DELAY_SECONDS", 0)
    ps.clear_cache()
    yield
    ps.clear_cache()


def _install(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(ps.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


RAW_MUSEUM = {
    "id": "abc123", "displayName": {"text": "British Museum"},
    "formattedAddress": "Great Russell St, London", "location": {"latitude": 51.5194, "longitude": -0.127},
    "types": ["museum", "tourist_attraction"], "businessStatus": "OPERATIONAL",
    "regularOpeningHours": {
        "periods": [{"open": {"day": 2, "hour": 10, "minute": 0}, "close": {"day": 2, "hour": 17, "minute": 30}}],
        "weekdayDescriptions": ["Tuesday: 10:00 AM – 5:30 PM"],
    },
}


def test_parse_place_reads_every_field():
    place = ps._parse_place(RAW_MUSEUM)
    assert (place.place_id, place.name, place.address) == ("abc123", "British Museum", "Great Russell St, London")
    assert (place.lat, place.lng) == (51.5194, -0.127)
    assert place.types == ("museum", "tourist_attraction") and place.business_status == "OPERATIONAL"
    assert place.periods[0]["open"]["hour"] == 10 and place.weekday_text == ("Tuesday: 10:00 AM – 5:30 PM",)


@pytest.mark.parametrize("raw", [
    {}, {"id": "x"}, {"location": {"latitude": 1, "longitude": 2}},
    {"id": "x", "location": {"latitude": "north", "longitude": 2}}, "not a dict", None,
])
def test_parse_place_skips_unusable_results(raw):
    assert ps._parse_place(raw) is None


def test_place_without_hours_has_unknown_hours_not_empty_hours():
    raw = {k: v for k, v in RAW_MUSEUM.items() if k != "regularOpeningHours"}
    assert ps._parse_place(raw).periods is None


def test_search_text_request_shape_and_result(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"], seen["headers"], seen["body"] = str(request.url), request.headers, json.loads(request.content)
        return httpx.Response(200, json={"places": [RAW_MUSEUM, {"id": "no-location"}]})
    _install(monkeypatch, handler)

    places = asyncio.run(ps.search_text("British Museum London", lat=51.5, lng=-0.12, radius_m=900_000, limit=99))

    assert [p.name for p in places] == ["British Museum"]  # the unusable result is dropped
    assert seen["url"] == "https://places.googleapis.com/v1/places:searchText"
    assert seen["headers"]["x-goog-api-key"] == "test-key-123"
    assert seen["headers"]["x-goog-fieldmask"] == ps.FIELD_MASK
    assert "regularOpeningHours" in ps.FIELD_MASK and "photos" not in ps.FIELD_MASK
    assert seen["body"]["textQuery"] == "British Museum London"
    assert seen["body"]["pageSize"] == 20                                   # clamped to the API ceiling
    assert seen["body"]["locationBias"]["circle"]["radius"] == 50_000.0     # clamped to the API maximum
    assert seen["body"]["locationBias"]["circle"]["center"] == {"latitude": 51.5, "longitude": -0.12}


def test_search_text_without_location_has_no_bias_and_blank_query_makes_no_call(monkeypatch):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={})
    _install(monkeypatch, handler)

    assert asyncio.run(ps.search_text("Tate Modern")) == []
    assert "locationBias" not in calls[0]
    assert asyncio.run(ps.search_text("   ")) == [] and asyncio.run(ps.search_text("")) == []
    assert len(calls) == 1


def test_search_nearby_request_shape(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"], seen["body"] = str(request.url), json.loads(request.content)
        return httpx.Response(200, json={"places": [RAW_MUSEUM]})
    _install(monkeypatch, handler)

    places = asyncio.run(ps.search_nearby(51.5, -0.12, radius_m=2_000, included_types=["museum"], limit=5))

    assert len(places) == 1 and seen["url"].endswith("places:searchNearby")
    assert seen["body"]["includedTypes"] == ["museum"] and seen["body"]["maxResultCount"] == 5
    assert seen["body"]["locationRestriction"]["circle"]["radius"] == 2_000.0


def test_empty_result_is_a_finding_not_an_error(monkeypatch):
    _install(monkeypatch, lambda request: httpx.Response(200, json={}))
    assert asyncio.run(ps.search_text("Nonexistent Venue Xyzzy")) == []


def test_no_key_means_unavailable_not_empty(monkeypatch):
    monkeypatch.setattr(ps.settings, "google_places_api_key", "")
    assert ps.is_configured() is False
    with pytest.raises(ps.PlacesUnavailable):
        asyncio.run(ps.search_text("British Museum"))


def test_server_errors_are_retried_then_succeed(monkeypatch):
    statuses = iter([503, 200])

    def handler(request):
        status = next(statuses)
        return httpx.Response(status, json={"places": [RAW_MUSEUM]} if status == 200 else {})
    _install(monkeypatch, handler)

    assert len(asyncio.run(ps.search_text("British Museum"))) == 1


def test_gives_up_after_the_attempt_limit(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(500)
    _install(monkeypatch, handler)

    with pytest.raises(ps.PlacesUnavailable):
        asyncio.run(ps.search_text("British Museum"))
    assert len(calls) == ps.MAX_ATTEMPTS


def test_timeouts_become_unavailable(monkeypatch):
    def handler(request):
        raise httpx.ConnectTimeout("slow")
    _install(monkeypatch, handler)

    with pytest.raises(ps.PlacesUnavailable):
        asyncio.run(ps.search_text("British Museum"))


@pytest.mark.parametrize("status", [400, 403])
def test_client_errors_are_not_retried_and_never_leak_the_key(monkeypatch, status):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status, json={"error": {"message": "API key test-key-123 is invalid"}})
    _install(monkeypatch, handler)

    with pytest.raises(ps.PlacesUnavailable) as exc:
        asyncio.run(ps.search_text("British Museum"))
    assert len(calls) == 1
    assert "test-key-123" not in str(exc.value) and str(status) in str(exc.value)


def test_identical_searches_are_served_from_the_short_cache(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"places": [RAW_MUSEUM]})
    _install(monkeypatch, handler)

    asyncio.run(ps.search_text("British Museum", lat=51.5, lng=-0.12))
    asyncio.run(ps.search_text("British Museum", lat=51.5, lng=-0.12))
    assert len(calls) == 1
    asyncio.run(ps.search_text("Tate Modern", lat=51.5, lng=-0.12))
    assert len(calls) == 2
    ps.clear_cache()
    asyncio.run(ps.search_text("British Museum", lat=51.5, lng=-0.12))
    assert len(calls) == 3


def test_failed_searches_are_not_cached(monkeypatch):
    statuses = iter([403, 200])

    def handler(request):
        status = next(statuses)
        return httpx.Response(status, json={"places": [RAW_MUSEUM]} if status == 200 else {})
    _install(monkeypatch, handler)

    with pytest.raises(ps.PlacesUnavailable):
        asyncio.run(ps.search_text("British Museum"))
    assert len(asyncio.run(ps.search_text("British Museum"))) == 1


def test_the_cache_is_bounded_so_a_long_running_server_cannot_grow_it_forever(monkeypatch):
    monkeypatch.setattr(ps, "CACHE_MAX_ENTRIES", 5)
    _install(monkeypatch, lambda request: httpx.Response(200, json={"places": [RAW_MUSEUM]}))
    for i in range(12):
        asyncio.run(ps.search_text(f"query {i}"))
    assert len(ps._cache) == 5
    assert any("query 11" in key for key in ps._cache) and not any("query 0" in key for key in ps._cache)


def test_expired_cache_entries_are_dropped_when_a_new_one_is_stored(monkeypatch):
    _install(monkeypatch, lambda request: httpx.Response(200, json={"places": [RAW_MUSEUM]}))
    asyncio.run(ps.search_text("old query"))
    key = next(iter(ps._cache))
    ps._cache[key] = (ps._cache[key][0] - ps.CACHE_TTL_SECONDS - 1, ps._cache[key][1])
    asyncio.run(ps.search_text("new query"))
    assert len(ps._cache) == 1 and "new query" in next(iter(ps._cache))
