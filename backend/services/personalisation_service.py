from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from models.trip import Trip
from models.user_preference import UserPreference
from schemas.personalisation import Preferences, TripPreferences
from services.trips_service import get_owned_trip


def _stored_preferences(value: dict | UserPreference | None) -> Preferences | None:
    if not isinstance(value, (dict, UserPreference)):
        return None
    try:
        return Preferences.model_validate(value)
    except ValidationError:
        return None


async def get_profile(db: AsyncSession, user_id: int) -> Preferences:
    row = await db.get(UserPreference, user_id)
    return _stored_preferences(row) or Preferences()


async def _write_profile(db: AsyncSession, user_id: int, prefs: Preferences) -> None:
    values = prefs.model_dump(mode="json")
    stmt = insert(UserPreference).values(user_id=user_id, **values)
    await db.execute(stmt.on_conflict_do_update(
        index_elements=[UserPreference.user_id], set_={**values, "updated_at": func.now()}
    ))


async def update_profile(db: AsyncSession, user_id: int, prefs: Preferences) -> Preferences:
    await _write_profile(db, user_id, prefs)
    await db.commit()
    return prefs


async def get_trip_preferences(db: AsyncSession, trip_id: int, user_id: int) -> TripPreferences:
    trip = await get_owned_trip(db, trip_id, user_id)
    return await resolve_trip_preferences(db, trip)


async def resolve_trip_preferences(db: AsyncSession, trip: Trip) -> TripPreferences:
    """Resolve preferences for an already loaded, authorized trip."""
    override = _stored_preferences(trip.preferences)
    if override is None:
        return TripPreferences(trip_preferences=None, effective_preferences=await get_profile(db, trip.user_id))
    return TripPreferences(trip_preferences=override, effective_preferences=override)


async def update_trip_preferences(
    db: AsyncSession, trip_id: int, user_id: int, prefs: Preferences | None, save_to_profile: bool = False,
) -> TripPreferences:
    trip = await get_owned_trip(db, trip_id, user_id)
    trip.preferences = prefs.model_dump(mode="json") if prefs is not None else None
    if save_to_profile and prefs is not None:
        await _write_profile(db, user_id, prefs)
    effective = prefs if prefs is not None else await get_profile(db, user_id)
    await db.commit()
    return TripPreferences(trip_preferences=prefs, effective_preferences=effective)
