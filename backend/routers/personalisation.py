from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_db
from core.security import get_current_user
from schemas.personalisation import Preferences, TripPreferences
from services import personalisation_service as service

router = APIRouter(prefix="/api", tags=["personalisation"])
CurrentUser = Annotated[dict, Depends(get_current_user)]
Database = Annotated[AsyncSession, Depends(get_db)]


@router.get("/preferences")
async def get_profile(current_user: CurrentUser, db: Database) -> Preferences:
    return await service.get_profile(db, current_user["id"])


@router.put("/preferences")
async def update_profile(body: Preferences, current_user: CurrentUser, db: Database) -> Preferences:
    return await service.update_profile(db, current_user["id"], body)


@router.get("/trips/{trip_id}/preferences")
async def get_trip_preferences(trip_id: int, current_user: CurrentUser, db: Database) -> TripPreferences:
    return await service.get_trip_preferences(db, trip_id, current_user["id"])


@router.put("/trips/{trip_id}/preferences")
async def set_trip_preferences(
    trip_id: int, body: Preferences, current_user: CurrentUser, db: Database, save_to_profile: bool = False,
) -> TripPreferences:
    return await service.update_trip_preferences(db, trip_id, current_user["id"], body, save_to_profile)


@router.delete("/trips/{trip_id}/preferences")
async def clear_trip_preferences(trip_id: int, current_user: CurrentUser, db: Database) -> TripPreferences:
    return await service.update_trip_preferences(db, trip_id, current_user["id"], None)
