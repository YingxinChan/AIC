"""Google Places API (New) client: real venues plus their opening hours.

Used to replace "Claude invents a venue" with "Claude picks from places Google
returned" (see docs/DEMO_WEATHER_SWAP.md for the swap side), and to check venues
a user types in. Everything here is optional: with no GOOGLE_PLACES_API_KEY the
callers fall back to today's behaviour.

Errors are raised as PlacesUnavailable rather than returned as "no results", so
callers can tell "this place does not exist" (empty list) from "we could not
check" (exception) — the first is a finding, the second is not.
"""
import asyncio
import logging
import time
from dataclasses import dataclass

import httpx

from core.config import settings

logger = logging.getLogger(__name__)

BASE_URL = "https://places.googleapis.com/v1"
TIMEOUT_SECONDS = 8.0
MAX_ATTEMPTS = 2
RETRY_DELAY_SECONDS = 0.3
MAX_RESULTS = 20          # the API's per-request ceiling
MAX_RADIUS_METERS = 50_000.0
# Short on purpose: Google's terms limit how long most Places data may be kept,
# so this is only a de-dupe for repeated identical searches within one session.
CACHE_TTL_SECONDS = 3600
CACHE_MAX_ENTRIES = 500  # a long-running server must not grow this forever

# Billing is per request at the highest tier of the fields asked for, so only
# ask for what validation needs. Opening hours put a request in the Enterprise
# tier; there is no cheaper way to get them.
FIELD_MASK = ",".join(f"places.{name}" for name in (
    "id", "displayName", "formattedAddress", "location", "types",
    "businessStatus", "regularOpeningHours",
))


class PlacesUnavailable(Exception):
    """The lookup could not be completed (no key, network, quota, bad key)."""


@dataclass
class Place:
    place_id: str
    name: str
    address: str
    lat: float
    lng: float
    types: tuple[str, ...] = ()
    # "OPERATIONAL" | "CLOSED_TEMPORARILY" | "CLOSED_PERMANENTLY" | "" (unknown)
    business_status: str = ""
    # Google's raw opening periods, days numbered 0=Sunday..6=Saturday in the
    # place's local time. None = Google has no hours for this place.
    periods: tuple[dict, ...] | None = None
    weekday_text: tuple[str, ...] = ()


_cache: dict[str, tuple[float, list[Place]]] = {}


def is_configured() -> bool:
    return bool(settings.google_places_api_key)


def clear_cache() -> None:
    _cache.clear()


def _parse_place(raw: dict) -> Place | None:
    """One API place -> Place, or None if it lacks an id or a usable location."""
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    location = raw.get("location") or {}
    try:
        lat, lng = float(location["latitude"]), float(location["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    hours = raw.get("regularOpeningHours")
    periods, weekday_text = None, ()
    if isinstance(hours, dict) and isinstance(hours.get("periods"), list):
        periods = tuple(p for p in hours["periods"] if isinstance(p, dict))
        weekday_text = tuple(str(t) for t in hours.get("weekdayDescriptions") or ())
    return Place(
        place_id=str(raw["id"]),
        name=str((raw.get("displayName") or {}).get("text") or ""),
        address=str(raw.get("formattedAddress") or ""),
        lat=lat,
        lng=lng,
        types=tuple(str(t) for t in raw.get("types") or ()),
        business_status=str(raw.get("businessStatus") or ""),
        periods=periods,
        weekday_text=weekday_text,
    )


async def _post(path: str, body: dict) -> dict:
    if not is_configured():
        raise PlacesUnavailable("GOOGLE_PLACES_API_KEY is not set")
    headers = {
        "X-Goog-Api-Key": settings.google_places_api_key,
        "X-Goog-FieldMask": FIELD_MASK,
        "Content-Type": "application/json",
    }
    failure = "no attempt made"
    for attempt in range(MAX_ATTEMPTS):
        if attempt:
            await asyncio.sleep(RETRY_DELAY_SECONDS)
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.post(f"{BASE_URL}/{path}", json=body, headers=headers)
        except httpx.HTTPError as exc:
            failure = type(exc).__name__
            continue
        if response.status_code == 200:
            try:
                return response.json()
            except ValueError:
                raise PlacesUnavailable("Places API returned invalid JSON")
        if response.status_code == 429 or response.status_code >= 500:
            failure = f"HTTP {response.status_code}"
            continue
        # Other 4xx (invalid key, billing off, quota, bad request) won't change on
        # a retry. Status only — never the key or the response body.
        raise PlacesUnavailable(f"Places API rejected the request (HTTP {response.status_code})")
    raise PlacesUnavailable(f"Places API unreachable ({failure})")


async def _search(path: str, body: dict) -> list[Place]:
    key = f"{path}:{sorted(body.items(), key=lambda kv: kv[0])!r}"
    cached = _cache.get(key)
    if cached and time.monotonic() - cached[0] < CACHE_TTL_SECONDS:
        return list(cached[1])
    data = await _post(path, body)
    places = [p for p in (_parse_place(raw) for raw in data.get("places") or []) if p]
    _remember(key, places)
    return list(places)


def _remember(key: str, places: list[Place]) -> None:
    now = time.monotonic()
    for stale in [k for k, (stamp, _) in _cache.items() if now - stamp >= CACHE_TTL_SECONDS]:
        del _cache[stale]
    while len(_cache) >= CACHE_MAX_ENTRIES:
        del _cache[next(iter(_cache))]  # dicts keep insertion order, so this is the oldest
    _cache[key] = (now, places)


def _circle(lat: float, lng: float, radius_m: float) -> dict:
    return {"center": {"latitude": lat, "longitude": lng},
            "radius": float(min(max(radius_m, 1.0), MAX_RADIUS_METERS))}


async def search_text(
    query: str, *, lat: float | None = None, lng: float | None = None,
    radius_m: float = 10_000, limit: int = MAX_RESULTS,
) -> list[Place]:
    """Free-text search ("British Museum London"), biased towards (lat, lng).
    [] means Google found nothing; PlacesUnavailable means we could not ask."""
    if not query or not query.strip():
        return []
    body: dict = {
        "textQuery": query.strip(),
        "pageSize": max(1, min(limit, MAX_RESULTS)),
        "languageCode": "en",
    }
    if lat is not None and lng is not None:
        body["locationBias"] = {"circle": _circle(lat, lng, radius_m)}
    return await _search("places:searchText", body)


async def search_nearby(
    lat: float, lng: float, *, radius_m: float = 3_000,
    included_types: list[str] | None = None, limit: int = MAX_RESULTS,
) -> list[Place]:
    """Places of the given Google types within radius_m of (lat, lng)."""
    body: dict = {
        "locationRestriction": {"circle": _circle(lat, lng, radius_m)},
        "maxResultCount": max(1, min(limit, MAX_RESULTS)),
        "rankPreference": "POPULARITY",
        "languageCode": "en",
    }
    if included_types:
        body["includedTypes"] = list(included_types)
    return await _search("places:searchNearby", body)
