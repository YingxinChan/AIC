"""A shortlist of real places for Claude to choose from.

Instead of letting Claude invent venues, we fetch real ones from Google first and
make Claude pick from the list. The searches are generic, by kind of place only
(sights, museums, parks, food, evening). Matching places to a traveller's
interests is deliberately not done here.
"""
import asyncio
import logging

from services import places_service
from services.places_service import Place, PlacesUnavailable

logger = logging.getLogger(__name__)

# (bucket, query template). One Google request each, so this list is the cost per trip.
SEARCHES: tuple[tuple[str, str], ...] = (
    ("sights", "top tourist attractions in {city}"),
    ("museums", "museums and galleries in {city}"),
    ("parks", "parks and gardens in {city}"),
    ("food", "popular restaurants in {city}"),
    ("evening", "evening entertainment and nightlife in {city}"),
)
SEARCH_RADIUS_METERS = 15000
MAX_CANDIDATES = 100  # 5 searches x 20 results; the prompt asks for 3-4 activities a day
OVERALL_TIMEOUT_SECONDS = 12


async def build_candidates(
    city: str, lat: float, lng: float, *, max_candidates: int = MAX_CANDIDATES,
) -> list[Place]:
    """Real, still-operating places around (lat, lng), de-duplicated, at most max_candidates.

    Each bucket contributes in turn so no single kind of place crowds out the rest.
    Raises PlacesUnavailable only if nothing could be fetched at all; if some
    searches fail the others still count. An empty list means Google had no results."""
    if not city or not places_service.is_configured():
        raise PlacesUnavailable("candidate search is not available")

    async def one(template: str) -> list[Place]:
        return await places_service.search_text(
            template.format(city=city), lat=lat, lng=lng, radius_m=SEARCH_RADIUS_METERS,
        )

    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(one(template) for _, template in SEARCHES), return_exceptions=True),
            timeout=OVERALL_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise PlacesUnavailable("candidate search timed out")

    buckets: list[list[Place]] = []
    failures = 0
    for (bucket, _), result in zip(SEARCHES, results):
        if isinstance(result, BaseException):
            failures += 1
            logger.warning("candidate search %r failed: %s", bucket, type(result).__name__)
            continue
        buckets.append(result)
    if failures == len(SEARCHES):
        raise PlacesUnavailable("every candidate search failed")

    picked: list[Place] = []
    seen: set[str] = set()
    for rank in range(max((len(b) for b in buckets), default=0)):
        for bucket in buckets:
            if rank >= len(bucket):
                continue
            place = bucket[rank]
            if place.place_id in seen or place.business_status == "CLOSED_PERMANENTLY":
                continue
            seen.add(place.place_id)
            picked.append(place)
            if len(picked) >= max_candidates:
                return picked
    return picked
