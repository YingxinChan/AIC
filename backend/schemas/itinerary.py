from datetime import date
from pydantic import BaseModel

class ActivityOut(BaseModel):
    id: int
    day_date: date
    name: str
    type: str
    time_slot: str
    location: str
    description: str
    lat: float
    lng: float
    is_swapped: bool
    original_categories: list[str] | None = None
    alternate_categories: list[str] | None = None
    alternate_name: str
    alternate_location: str
    swap_reason: str
    swap_status: str
    weather_sensitivity: str
    is_fixed: bool
    place_id: str = ""
    validation_status: str = ""
    validation_note: str = ""

class ItineraryDayOut(BaseModel):
    date: date
    activities: list[ActivityOut]

class ItineraryOut(BaseModel):
    days: list[ItineraryDayOut]

class UpdateActivityRequest(BaseModel):
    day_date: date | None = None
    time_slot: str | None = None
    name: str | None = None
    location: str | None = None
    lat: float | None = None
    lng: float | None = None
    is_fixed: bool | None = None

class CreateActivityRequest(BaseModel):
    day_date: date
    time_slot: str
    name: str
    location: str
    lat: float
    lng: float
    type: str  # "indoor" | "outdoor"
    is_fixed: bool = False
