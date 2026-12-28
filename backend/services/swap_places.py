"""Real places for a weather swap to choose from.

Same idea as itinerary_places for generation, but scoped to one activity: search
near where it is, keep only places that are open at its day and time slot, and let
Claude pick from those. Because the list is already filtered, nothing needs checking
or redoing afterwards. Generic searches only; matching places to the traveller's
interests is not done here.
"""
import asyncio
import logging

from models.activity import Activity
from models.trip import Trip
from services import activity_validation as av
from services import itinerary_places, places_service
from services.places_service import Place, PlacesUnavailable

logger = logging.getLogger(__name__)

# One Google request each. Mixed on purpose: Claude decides indoor or outdoor from the
# weather reason, so it needs both kinds to choose from.
SEARCHES: tuple[str, ...] = (
    "museums and galleries in {city}",
    "top attractions and things to do in {city}",
    "parks and gardens in {city}",
)
SEARCH_RADIUS_METERS = 3000
MIN_CANDIDATES = 3
MAX_CANDIDATES = 15
TIMEOUT_SECONDS = 8

SYSTEM_SUFFIX = (
    " The request includes a list of real places, each with an id, all open at this activity's "
    "time slot. Your alternative must be one of them: set place_id to its id exactly as listed and "
    "never invent a place or an id. Every other requirement above still applies — choose the one "
    "that is closest in spirit and reasonably near the original. Wherever these instructions ask "
    "you to use your own knowledge of the venue's location, use the listed place's name, address "
    "and coordinates instead."
)


def _norm(name: str) -> str:
    return " ".join(name.lower().split())


def _is_skipped(name: str, skip_names: list[str], destination: str) -> bool:
    """Is this the original activity, or something already planned or declined? Compared by
    meaning, not spelling: an activity saved as "British Museum" must not be offered Google's
    "The British Museum" as its own replacement."""
    return any(
        _norm(name) == _norm(skipped) or itinerary_places.same_place(skipped, name, destination)
        for skipped in skip_names
    )


def with_place_id(schema: dict) -> dict:
    out = dict(schema)
    out["properties"] = {**schema["properties"], "place_id": {"type": "string"}}
    out["required"] = [*schema["required"], "place_id"]
    return out


async def fetch_swap_candidates(
    activity: Activity, trip: Trip, exclude_names=(), declined_names=(),
) -> list[Place]:
    """Open-at-that-slot places near the activity, or [] when there is no usable shortlist
    (not configured, unknown location, Google failing, or too few results), in which case the
    swap simply works as it did before."""
    if not places_service.is_configured() or not (activity.lat or activity.lng) or not trip.destination:
        return []

    async def one(template: str) -> list[Place]:
        return await places_service.search_text(
            template.format(city=trip.destination), lat=activity.lat, lng=activity.lng,
            radius_m=SEARCH_RADIUS_METERS,
        )

    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(one(t) for t in SEARCHES), return_exceptions=True), timeout=TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.warning("swap candidates timed out, suggesting without them")
        return []
    buckets = [r for r in results if not isinstance(r, BaseException)]
    if not buckets:
        logger.warning("swap candidate searches all failed, suggesting without them")
        return []

    skip_names = [n for n in (*exclude_names, *declined_names, activity.name) if n]
    picked: list[Place] = []
    seen: set[str] = {activity.place_id} if activity.place_id else set()
    for rank in range(max(len(b) for b in buckets)):
        for bucket in buckets:
            if rank >= len(bucket):
                continue
            place = bucket[rank]
            if place.place_id in seen or _is_skipped(place.name, skip_names, trip.destination):
                continue
            seen.add(place.place_id)
            if av.check_hours(place, activity.day_date, activity.time_slot).status != av.VERIFIED:
                continue  # closed, or open for only part of the slot
            picked.append(place)
            if len(picked) >= MAX_CANDIDATES:
                return picked
    if len(picked) < MIN_CANDIDATES:
        logger.warning("only %d swap candidates open at that time, suggesting without them", len(picked))
        return []
    return picked


def prompt_block(candidates: list[Place]) -> str:
    return " " + itinerary_places.format_candidates(candidates)


def enrich(alternate: dict, by_id: dict[str, Place]) -> dict | None:
    """Claude's pick with the real place's name, address and coordinates, or None when the id
    isn't one of the listed places."""
    place = by_id.get(alternate.get("place_id", ""))
    if place is None:
        return None
    return {
        **alternate, "name": place.name[:255], "location": place.address[:255],
        "lat": place.lat, "lng": place.lng, "place_id": place.place_id,
    }
