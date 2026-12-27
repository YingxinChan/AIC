from schemas.personalisation import Preferences
from services.personalisation_constants import EnvironmentPreference, Interest


INTEREST_DESCRIPTIONS = {
    Interest.ART_MUSEUMS: "art galleries and museums",
    Interest.HISTORY_CULTURE: "historic sites and local culture",
    Interest.FOOD_DRINK: "local food and drink",
    Interest.NATURE_PARKS: "nature and parks",
    Interest.SHOPPING: "shops and markets",
    Interest.ARCHITECTURE: "distinctive architecture",
    Interest.ADVENTURE_SPORTS: "adventure activities and sports",
    Interest.ENTERTAINMENT: "live shows and entertainment",
    Interest.NIGHTLIFE: "nightlife and music venues",
    Interest.RELAXATION: "quiet places to relax",
}


def build_preference_prompt(preferences: Preferences) -> str:
    instructions = []
    if preferences.interests:
        interests = ", ".join(INTEREST_DESCRIPTIONS[item] for item in preferences.interests)
        instructions.append(f"Among suitable options, favor experiences involving {interests}.")
    if preferences.environment_preference != EnvironmentPreference.BALANCED:
        setting = preferences.environment_preference.value
        instructions.append(f"When equally suitable, favor {setting} activities.")
    if instructions:
        instructions.append(
            "Keep the itinerary varied and include destination highlights. Weather suitability, "
            "fixed commitments, opening hours, realistic timing and travel distances take priority."
        )
    return " ".join(instructions)
