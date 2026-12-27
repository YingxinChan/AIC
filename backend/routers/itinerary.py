from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from core.database import get_db
from core.security import get_current_user
from schemas.itinerary import CreateActivityRequest, UpdateActivityRequest
from services import itinerary_service

router = APIRouter(prefix="/api/trips/{trip_id}/itinerary", tags=["itinerary"])

@router.get("/")
async def get_itinerary(
    trip_id: int,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.get_itinerary(trip_id, db, current_user["id"])

@router.post("/generate")
async def generate_itinerary(
    trip_id: int,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.generate_itinerary(trip_id, db, current_user["id"])

@router.post("/activities")
async def create_activity(
    trip_id: int,
    body: CreateActivityRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.create_activity(trip_id, body, db, current_user["id"])

@router.patch("/activities/{activity_id}")
async def update_activity(
    trip_id: int,
    activity_id: int,
    body: UpdateActivityRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.update_activity(trip_id, activity_id, body, db, current_user["id"])

@router.delete("/activities/{activity_id}")
async def delete_activity(
    trip_id: int,
    activity_id: int,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.delete_activity(trip_id, activity_id, db, current_user["id"])


@router.post("/activities/{activity_id}/swap/accept")
async def accept_swap(
    trip_id: int,
    activity_id: int,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.accept_swap_for_user(trip_id, activity_id, db, current_user["id"])

@router.post("/activities/{activity_id}/swap/reject")
async def reject_swap(
    trip_id: int,
    activity_id: int,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.reject_swap_for_user(trip_id, activity_id, db, current_user["id"])


@router.post("/activities/{activity_id}/swap/another")
async def suggest_another_swap(
    trip_id: int,
    activity_id: int,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.suggest_another_for_user(trip_id, activity_id, db, current_user["id"])

@router.post("/activities/{activity_id}/swap/reopen")
async def reopen_swap(
    trip_id: int,
    activity_id: int,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await itinerary_service.reopen_swap_for_user(trip_id, activity_id, db, current_user["id"])
