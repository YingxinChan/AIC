from enum import Enum


class Interest(str, Enum):
    ART_MUSEUMS = "art_museums"
    HISTORY_CULTURE = "history_culture"
    FOOD_DRINK = "food_drink"
    NATURE_PARKS = "nature_parks"
    SHOPPING = "shopping"
    ARCHITECTURE = "architecture"
    ADVENTURE_SPORTS = "adventure_sports"
    ENTERTAINMENT = "entertainment"
    NIGHTLIFE = "nightlife"
    RELAXATION = "relaxation"


class EnvironmentPreference(str, Enum):
    INDOOR = "indoor"
    BALANCED = "balanced"
    OUTDOOR = "outdoor"


CATEGORY_SCHEMA = {
    "description": "Interest categories that describe this activity itself. Use [] if none apply.",
    "type": "array",
    "items": {"type": "string", "enum": [interest.value for interest in Interest]},
}


def activity_categories(value: object) -> list[str] | None:
    """Malformed or absent classification is unknown. An empty list is a valid classification."""
    if not isinstance(value, list):
        return None
    try:
        return list(dict.fromkeys(Interest(item).value for item in value))
    except (ValueError, TypeError):
        return None
