import pytest

from schemas.personalisation import Preferences
from services.personalisation_constants import activity_categories
from services.personalisation_prompt import build_preference_prompt


def test_default_preferences_add_no_text():
    assert build_preference_prompt(Preferences()) == ""


@pytest.mark.parametrize("setting", ["indoor", "balanced", "outdoor"])
def test_preferences_steer_only_suitable_choices(setting):
    prompt = build_preference_prompt(Preferences(
        interests=["art_museums", "food_drink"], environment_preference=setting,
    ))
    assert "art galleries and museums, local food and drink" in prompt
    assert "Weather suitability" in prompt and "take priority" in prompt
    assert ("When equally suitable" in prompt) == (setting != "balanced")
    if setting != "balanced":
        assert f"favor {setting}" in prompt


@pytest.mark.parametrize(("raw", "expected"), [
    (None, None), ("shopping", None), ([{}], None), (["shopping", "bad"], None),
    ([], []), (["food_drink", "shopping", "food_drink"], ["food_drink", "shopping"]),
])
def test_activity_categories(raw, expected):
    assert activity_categories(raw) == expected
