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
