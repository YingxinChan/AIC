"""Look up a place the traveller added or edited by hand, and record whether it is open.

This only ever *records* a result. The name, address and map pin the traveller chose are
never changed, and nothing here removes or replaces their activity. If Google can't match
the name (a personal item like "Lunch with Mia", or no key, or Google down) the result is
"unchecked" and nothing is shown, because that isn't a problem to warn about.
"""
import logging
from datetime import date, datetime

from services import activity_validation as av
from services import places_service
from services.itinerary_places import best_match, km_between
from services.places_service import PlacesUnavailable

logger = logging.getLogger(__name__)

SEARCH_RADIUS_METERS = 1500
MAX_DISTANCE_KM = 3  # a match farther than this from the traveller's pin is another branch, not their place
COLUMN_LIMIT = 255


def unchecked() -> dict:
    return {"place_id": "", "validation_status": "", "validation_note": "", "validated_at": None}


async def check_activity(
    name: str, destination: str, lat: float, lng: float, day: date, time_slot: str,
) -> dict:
    """The place_id / validation_* fields to store for this activity. Never raises."""
    if not name.strip() or not places_service.is_configured() or not (lat or lng):
        return unchecked()
    try:
        found = await places_service.search_text(
            f"{name} {destination}".strip(), lat=lat, lng=lng, radius_m=SEARCH_RADIUS_METERS, limit=3,
        )
    except PlacesUnavailable as exc:
        logger.warning("checking a user-added place failed: %s", exc)
        return unchecked()
    place = best_match(name, found, destination, near=(lat, lng))  # nearest branch if it is a chain
    if place is None or km_between((lat, lng), (place.lat, place.lng)) > MAX_DISTANCE_KM:
        return unchecked()
    result = av.check_hours(place, day, time_slot)
    return {
        "place_id": place.place_id,
        "validation_status": result.status,
        "validation_note": result.note[:COLUMN_LIMIT],
        "validated_at": datetime.utcnow(),
    }
