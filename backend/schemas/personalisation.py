from pydantic import BaseModel, ConfigDict, Field, field_validator

from services.personalisation_constants import EnvironmentPreference, Interest


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    interests: list[Interest] = Field(default_factory=list)
    environment_preference: EnvironmentPreference = EnvironmentPreference.BALANCED

    @field_validator("interests")
    @classmethod
    def unique_interests(cls, interests: list[Interest]) -> list[Interest]:
        return list(dict.fromkeys(interests))


class TripPreferences(BaseModel):
    trip_preferences: Preferences | None
    effective_preferences: Preferences
