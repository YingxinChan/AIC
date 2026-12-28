import asyncio
import json
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from models.activity import Activity
from services.weather_rules import RainRule, WeatherRiskRule
from models.swap_suggestion import SwapSuggestion
from models.trip import Trip
from tests.conftest import _TestSessionLocal, history_rows

LONDON_COORDS = (51.5074, -0.1278)
TODAY = date.today()


def _get_activity_by_name(trip_id, name):
    async def _inner():
        async with _TestSessionLocal() as db:
            result = await db.execute(
                select(Activity).where(Activity.trip_id == trip_id, Activity.name == name)
            )
            return result.scalar_one()
    return asyncio.run(_inner())


def _create_trip(auth_client, start="2026-08-01", end="2026-08-02", destination=None, original_plan=None, hotel_address=None):
    body = {"name": "Test Trip", "start_date": start, "end_date": end}
    if destination is not None:
        body["destination"] = destination
    if original_plan is not None:
        body["original_plan"] = original_plan
    if hotel_address is not None:
        body["hotel_address"] = hotel_address
    response = auth_client.post("/api/trips/", json=body)
    return response.json()["id"]


def _mock_claude(monkeypatch, fake_days=None):
    fake_days = fake_days or {
        "days": [{"activities": [
            {"name": "British Museum", "type": "indoor", "time_slot": "09:00 - 11:00",
             "location": "Great Russell St", "description": "Explore world history."},
        ]}]
    }
    fake_block = MagicMock(type="text", text=json.dumps(fake_days))
    fake_response = MagicMock(content=[fake_block])
    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(return_value=fake_response)
    monkeypatch.setattr("services.itinerary_service.settings.anthropic_api_key", "fake-key")
    monkeypatch.setattr(
        "services.itinerary_service.anthropic.AsyncAnthropic",
        lambda **kwargs: mock_client,
    )
    return mock_client


def test_get_itinerary_requires_auth(client):
    response = client.get("/api/trips/1/itinerary/")
    assert response.status_code == 401


def test_get_itinerary_404_for_missing_trip(auth_client):
    response = auth_client.get("/api/trips/999999/itinerary/")
    assert response.status_code == 404


def test_get_itinerary_404_for_another_users_trip(auth_client, other_auth_client):
    trip_id = _create_trip(auth_client)
    response = other_auth_client.get(f"/api/trips/{trip_id}/itinerary/")
    assert response.status_code == 404


def test_get_itinerary_not_generated_yet(auth_client):
    trip_id = _create_trip(auth_client)
    response = auth_client.get(f"/api/trips/{trip_id}/itinerary/")
    assert response.status_code == 200
    assert response.json()["status"] == "not_generated"


def test_generate_itinerary_without_api_key_returns_not_configured(auth_client, monkeypatch):
    monkeypatch.setattr("services.itinerary_service.settings.anthropic_api_key", "")
    trip_id = _create_trip(auth_client)

    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")
    assert response.status_code == 200
    assert response.json()["status"] == "not_configured"


def test_generate_itinerary_persists_activities(auth_client, monkeypatch):
    fake_days = {
        "days": [
            {"activities": [
                {"name": "British Museum", "type": "indoor", "time_slot": "09:00 - 11:00",
                 "location": "Great Russell St", "description": "Explore world history."},
            ]},
            {"activities": [
                {"name": "Hyde Park", "type": "outdoor", "time_slot": "10:00 - 12:00",
                 "location": "Hyde Park", "description": "Walk through the park."},
            ]},
        ]
    }
    _mock_claude(monkeypatch, fake_days)

    trip_id = _create_trip(auth_client)
    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")
    assert response.status_code == 200

    days = response.json()["days"]
    assert len(days) == 2
    assert days[0]["activities"][0]["name"] == "British Museum"
    assert days[1]["activities"][0]["type"] == "outdoor"

    # GET should now reflect the persisted activities too
    get_response = auth_client.get(f"/api/trips/{trip_id}/itinerary/")
    assert len(get_response.json()["days"]) == 2


def test_generate_itinerary_preserves_fixed_activities_instead_of_deleting_them(auth_client, monkeypatch):
    trip_id, fixed_activity_id = _generate_one_activity(
        auth_client, monkeypatch, start="2026-08-01", end="2026-08-02",
    )

    async def _mark_fixed():
        async with _TestSessionLocal() as db:
            result = await db.execute(select(Activity).where(Activity.id == fixed_activity_id))
            activity = result.scalar_one()
            activity.is_fixed = True
            activity.name = "Timed Museum Ticket"
            await db.commit()
    asyncio.run(_mark_fixed())

    # A second, fresh generate() call — different fake activities than the
    # ones already persisted, simulating a real regenerate.
    _mock_claude(monkeypatch, {
        "days": [
            {"activities": [
                {"name": "Tower of London", "type": "outdoor", "time_slot": "09:00 - 11:00",
                 "location": "Tower Hill", "description": "Historic castle."},
            ]},
            {"activities": [
                {"name": "Camden Market", "type": "outdoor", "time_slot": "10:00 - 12:00",
                 "location": "Camden", "description": "Browse the market."},
            ]},
        ]
    })

    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")
    assert response.status_code == 200

    all_activities = [a for day in response.json()["days"] for a in day["activities"]]
    activity_ids = {a["id"] for a in all_activities}
    activity_names = {a["name"] for a in all_activities}

    # The fixed activity survives — same id, same content — alongside the
    # newly generated ones, not replaced by them.
    assert fixed_activity_id in activity_ids
    assert "Timed Museum Ticket" in activity_names
    assert "Tower of London" in activity_names
    assert "Camden Market" in activity_names


def test_generate_itinerary_tells_claude_about_fixed_activities_in_the_prompt(auth_client, monkeypatch):
    trip_id, fixed_activity_id = _generate_one_activity(
        auth_client, monkeypatch, start="2026-08-01", end="2026-08-02",
    )

    async def _mark_fixed():
        async with _TestSessionLocal() as db:
            result = await db.execute(select(Activity).where(Activity.id == fixed_activity_id))
            activity = result.scalar_one()
            activity.is_fixed = True
            activity.name = "Timed Museum Ticket"
            activity.location = "Great Russell St"
            activity.time_slot = "09:00 - 11:00"
            activity.day_date = date(2026, 8, 1)
            await db.commit()
    asyncio.run(_mark_fixed())

    mock_client = _mock_claude(monkeypatch)
    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Timed Museum Ticket" in prompt
    assert "already booked" in prompt
    assert "Day 1" in prompt


def test_generate_itinerary_persists_weather_sensitivity_tags(auth_client, monkeypatch):
    fake_days = {
        "days": [
            {"activities": [
                {"name": "Primrose Hill Viewpoint", "type": "outdoor", "time_slot": "09:00 - 10:00",
                 "location": "Primrose Hill", "description": "City skyline view.",
                 "weather_sensitivity": ["view_dependent", "strenuous_outdoor"]},
            ]},
        ]
    }
    _mock_claude(monkeypatch, fake_days)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    activity = _get_activity_by_name(trip_id, "Primrose Hill Viewpoint")
    assert set(activity.weather_sensitivity.split(",")) == {"view_dependent", "strenuous_outdoor"}


def test_generate_itinerary_persists_empty_weather_sensitivity_as_empty_string(auth_client, monkeypatch):
    fake_days = {
        "days": [
            {"activities": [
                {"name": "British Museum", "type": "indoor", "time_slot": "09:00 - 11:00",
                 "location": "Great Russell St", "description": "Explore world history.",
                 "weather_sensitivity": []},
            ]},
        ]
    }
    _mock_claude(monkeypatch, fake_days)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    activity = _get_activity_by_name(trip_id, "British Museum")
    assert activity.weather_sensitivity == ""


def test_generate_itinerary_prompt_includes_targeted_rule_steering_when_triggered(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": False, "visibility_km": 0.8},
            {"date": (TODAY + timedelta(days=1)).isoformat(), "heavy_rain_warning": False, "visibility_km": 5.0},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Day 1 may not be suitable for viewpoint or scenic-vista activities" in prompt


def test_generate_itinerary_prompt_omits_targeted_rule_steering_when_not_triggered(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": False, "visibility_km": 8.0},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "viewpoint or scenic-vista activities" not in prompt


def test_generate_itinerary_prompt_includes_multiple_rule_sentences_independently(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": True, "heavy_rain_probability": 90.0,
             "wind_level": "Very Strong"},
            {"date": (TODAY + timedelta(days=1)).isoformat(), "heavy_rain_warning": False, "wind_level": "Calm"},
        ],
    )
    # No hourly data -> rain falls back to the blanket sentence (asserted
    # below), rather than the windowed one — covered separately by the
    # hourly-window-specific tests.
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Heavy rain is already forecast for day 1" in prompt
    assert "Day 1 may not be suitable for boat tours, cable cars, or other wind-exposed activities" in prompt


class _FakeBlanketRule(WeatherRiskRule):
    """A stand-in for a hypothetical future blanket rule (avoid_phrase is
    None, same as RainRule) that ISN'T rain — used to prove the windowed-day
    dispatch keys off rule.id == "rain" specifically, not off avoid_phrase
    being None. Before the fix, this rule's day 1 would have incorrectly
    picked up rain's rain_windows sentence just because avoid_phrase is None
    on both rules and their day numbers happen to coincide."""
    id = "fake_blanket"

    def day_triggers(self, forecast_day):
        return True

    def reason(self, forecast_day):
        return "Fake blanket condition expected"


def test_a_future_non_rain_blanket_rule_does_not_pick_up_rains_windowed_sentence(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    monkeypatch.setattr(
        "services.itinerary_service.ACTIVE_RULES",
        [RainRule(), _FakeBlanketRule()],
    )
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=TODAY.isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": True, "heavy_rain_probability": 80.0},
        ],
    )
    # Real hourly data so rain gets a specific window (not the blanket
    # sentence) — this is exactly the case that could leak into the fake
    # rule's day 1 if the dispatch were keyed off avoid_phrase instead of id.
    monkeypatch.setattr(
        "services.itinerary_service.get_hourly_weather",
        lambda lat, lon, start, end: [
            {"time": f"{TODAY.isoformat()}T09:00", "rain_probability": 85},
            {"time": f"{TODAY.isoformat()}T10:00", "rain_probability": 90},
        ],
    )

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Day 1 has rain expected roughly between 09:00 and 11:00" in prompt
    # The fake rule shares day 1 with rain but must get its own generic
    # wording, never rain's window text.
    assert prompt.count("rain expected roughly") == 1


def test_generate_itinerary_system_prompt_mentions_weather_sensitivity_tagging(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    system_prompt = mock_client.messages.create.call_args.kwargs["system"]
    assert "weather_sensitivity" in system_prompt
    assert "view_dependent" in system_prompt
    assert "rearrange which activities fall on which day" in system_prompt


def test_generate_itinerary_prompt_excludes_flight_context_when_unset(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "lands in London" not in prompt
    assert "departs London" not in prompt


def test_generate_itinerary_prompt_includes_only_arrival_when_departure_unset(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)
    auth_client.patch(f"/api/trips/{trip_id}/flight", json={
        "leg": "arrival", "flight_number": "BA 112", "airline": "British Airways", "time": "14:00"
    })

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "lands in London at 14:00" in prompt
    assert "departs London" not in prompt


def test_generate_itinerary_prompt_includes_arrival_and_departure(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)
    auth_client.patch(f"/api/trips/{trip_id}/flight", json={
        "leg": "arrival", "flight_number": "BA 112", "airline": "British Airways", "time": "14:00"
    })
    auth_client.patch(f"/api/trips/{trip_id}/flight", json={
        "leg": "departure", "flight_number": "FR 3110", "airline": "Ryanair", "time": "09:00"
    })

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "lands in London at 14:00" in prompt
    assert "departs London at 09:00" in prompt


def test_generate_itinerary_prompt_uses_trip_destination_not_hardcoded_london(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client, destination="Paris")
    auth_client.patch(f"/api/trips/{trip_id}/flight", json={
        "leg": "arrival", "flight_number": "BA 112", "airline": "British Airways", "time": "14:00"
    })

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    call = mock_client.messages.create.call_args
    system_prompt = call.kwargs["system"]
    user_prompt = call.kwargs["messages"][0]["content"]

    assert "Paris" in system_prompt
    assert "Paris" in user_prompt
    assert "lands in Paris at 14:00" in user_prompt
    assert "London" not in system_prompt
    assert "London" not in user_prompt


def test_generate_itinerary_prompt_excludes_original_plan_when_unset(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "already has some ideas" not in prompt


def test_generate_itinerary_prompt_includes_original_plan_when_set(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(
        auth_client,
        original_plan="Really want to see the changing of the guard and a West End show.",
    )

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "already has some ideas" in prompt
    assert "changing of the guard and a West End show" in prompt


def test_generate_itinerary_prompt_orders_day_time_then_plan(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client, original_plan="Visit the Tate Modern.")
    auth_client.patch(f"/api/trips/{trip_id}/flight", json={
        "leg": "arrival", "flight_number": "BA 112", "airline": "British Airways", "time": "14:00"
    })

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    # day count/destination, then arrival/departure time, then the user's own plan — in that order
    assert prompt.index("day") < prompt.index("lands in London") < prompt.index("Tate Modern")


def test_generate_itinerary_system_prompt_always_includes_routing_instruction(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    system_prompt = mock_client.messages.create.call_args.kwargs["system"]
    assert "geographic area" in system_prompt
    assert "one-directional route" in system_prompt


def test_generate_itinerary_prompt_excludes_hotel_when_unset(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "is staying at" not in prompt


def test_generate_itinerary_prompt_includes_hotel_when_set(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client, hotel_address="45 Park Lane, London W1K 1PN")

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "is staying at 45 Park Lane, London W1K 1PN" in prompt


def test_generate_itinerary_prompt_orders_day_time_hotel_then_plan(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(
        auth_client, original_plan="Visit the Tate Modern.", hotel_address="45 Park Lane, London",
    )
    auth_client.patch(f"/api/trips/{trip_id}/flight", json={
        "leg": "arrival", "flight_number": "BA 112", "airline": "British Airways", "time": "14:00"
    })

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert (
        prompt.index("day") < prompt.index("lands in London")
        < prompt.index("is staying at") < prompt.index("Tate Modern")
    )


def test_generate_itinerary_scales_max_tokens_with_trip_length(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-14")  # 14 days

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    max_tokens = mock_client.messages.create.call_args.kwargs["max_tokens"]
    assert max_tokens > 4096  # the fixed default that truncated longer trips
    assert max_tokens <= 16000


def test_generate_itinerary_short_trip_keeps_default_max_tokens(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-02")  # 2 days

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    assert mock_client.messages.create.call_args.kwargs["max_tokens"] == 4096


def test_generate_itinerary_handles_truncated_json_gracefully(auth_client, monkeypatch):
    fake_block = MagicMock(type="text", text='{"days": [{"activities": [{"name": "Truncated mid')
    fake_response = MagicMock(content=[fake_block])
    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(return_value=fake_response)
    monkeypatch.setattr("services.itinerary_service.settings.anthropic_api_key", "fake-key")
    monkeypatch.setattr("services.itinerary_service.anthropic.AsyncAnthropic", lambda **kwargs: mock_client)

    trip_id = _create_trip(auth_client)
    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    assert response.status_code == 200
    assert response.json()["status"] == "error"
    assert "cut off" in response.json()["message"]


def test_generate_itinerary_prompts_indoor_for_days_already_forecast_rainy(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=2)).isoformat())

    day2 = (TODAY + timedelta(days=1)).isoformat()
    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": False, "heavy_rain_probability": 5.0},
            {"date": day2, "heavy_rain_warning": True, "heavy_rain_probability": 80.0},
            {"date": (TODAY + timedelta(days=2)).isoformat(), "heavy_rain_warning": False, "heavy_rain_probability": 3.0},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Heavy rain is already forecast for day 2" in prompt
    assert "plan only indoor activities" in prompt


def test_generate_itinerary_prompt_uses_rainy_window_when_hourly_data_available(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": True, "heavy_rain_probability": 80.0},
        ],
    )
    monkeypatch.setattr(
        "services.itinerary_service.get_hourly_weather",
        lambda lat, lon, start, end: [
            {"time": f"{TODAY.isoformat()}T09:00", "rain_probability": 85},
            {"time": f"{TODAY.isoformat()}T10:00", "rain_probability": 90},
            {"time": f"{TODAY.isoformat()}T14:00", "rain_probability": 5},
        ],
    )

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Day 1 has rain expected roughly between 09:00 and 11:00" in prompt
    assert "Heavy rain is already forecast for day 1 of this trip" not in prompt


def test_generate_itinerary_prompt_thunderstorm_stays_blanket_even_with_hourly_data(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": False, "weather_code": 95},
        ],
    )
    monkeypatch.setattr(
        "services.itinerary_service.get_hourly_weather",
        lambda lat, lon, start, end: [
            {"time": f"{TODAY.isoformat()}T09:00", "rain_probability": 0},
        ],
    )

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Heavy rain is already forecast for day 1 of this trip" in prompt
    assert "plan only indoor activities" in prompt
    assert "rain expected roughly between" not in prompt


def test_generate_itinerary_prompt_falls_back_to_blanket_when_hourly_fetch_fails(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": True, "heavy_rain_probability": 80.0},
        ],
    )

    def _raise(*args, **kwargs):
        raise RuntimeError("hourly weather API down")
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", _raise)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Heavy rain is already forecast for day 1 of this trip" in prompt
    assert "rain expected roughly between" not in prompt


def test_generate_itinerary_omits_rain_mention_when_forecast_is_clear(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": False, "heavy_rain_probability": 5.0},
            {"date": (TODAY + timedelta(days=1)).isoformat(), "heavy_rain_warning": False, "heavy_rain_probability": 2.0},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Heavy rain" not in prompt


def test_generate_itinerary_prompt_includes_temp_when_forecast_has_it(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "is_climatology": False, "heavy_rain_warning": False,
             "temp_max": 10.0, "temp_min": 4.0},
            {"date": (TODAY + timedelta(days=1)).isoformat(), "is_climatology": False, "heavy_rain_warning": False,
             "temp_max": 12.0, "temp_min": 6.0},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    # mean of 10.0, 4.0, 12.0, 6.0 = 8.0
    assert "average around 8.0°C" in prompt


def test_generate_itinerary_prompt_omits_temp_sentence_when_no_temp_data(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "is_climatology": False, "heavy_rain_warning": False},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "average around" not in prompt


def test_generate_itinerary_prompt_temp_guidance_never_restricts_iconic_landmarks(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "is_climatology": False, "heavy_rain_warning": False,
             "temp_max": 2.0, "temp_min": -2.0},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "regardless of weather" in prompt
    assert "iconic must-see landmarks" in prompt


def test_generate_itinerary_climatology_days_mixed_with_real_days_dont_crash_rain_check(auth_client, monkeypatch):
    """A trip straddling the forecast horizon gets both real forecast days
    (with heavy_rain_warning) and climatology placeholder days (without real
    data) in the same result — the rule-steering loop must skip the
    climatology ones via is_climatology instead of misfiring on their
    None/absent fields, while their real temps (when present) still count
    toward the average."""
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(
        auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=16)).isoformat(),
    )

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "is_climatology": False, "heavy_rain_warning": True,
             "heavy_rain_probability": 90.0, "temp_max": 10.0, "temp_min": 4.0},
            {"date": (TODAY + timedelta(days=16)).isoformat(), "is_climatology": True,
             "temp_max": None, "temp_min": None},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    assert response.status_code == 200
    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Heavy rain is already forecast for day 1" in prompt
    assert "average around 7.0°C" in prompt  # mean of 10.0, 4.0 — climatology's Nones excluded
    assert prompt.index("Heavy rain") < prompt.index("average around")


def test_generate_itinerary_prompt_states_sunrise_and_sunset_when_available(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": False, "sunrise": "06:00 AM", "sunset": "08:45 PM"},
            {"date": (TODAY + timedelta(days=1)).isoformat(), "heavy_rain_warning": False,
             "sunrise": "06:02 AM", "sunset": "08:50 PM"},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "sunrise is around 06:00 AM" in prompt
    assert "sunset is around 08:45 PM" in prompt


def test_generate_itinerary_prompt_states_sunset_range_when_it_drifts_across_trip(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": False, "sunrise": "06:00 AM", "sunset": "07:00 PM"},
            {"date": (TODAY + timedelta(days=1)).isoformat(), "heavy_rain_warning": False,
             "sunrise": "06:02 AM", "sunset": "08:00 PM"},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "sunset is between 07:00 PM and 08:00 PM" in prompt


def test_generate_itinerary_omits_sunset_mention_when_forecast_lacks_sunrise_sunset_fields(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "heavy_rain_warning": False, "heavy_rain_probability": 5.0},
            {"date": (TODAY + timedelta(days=1)).isoformat(), "heavy_rain_warning": False, "heavy_rain_probability": 2.0},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "sunrise" not in prompt.lower()
    assert "sunset" not in prompt.lower()


def test_generate_itinerary_skips_sunset_mention_beyond_forecast_horizon(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    far_start = (TODAY + timedelta(days=60)).isoformat()
    far_end = (TODAY + timedelta(days=62)).isoformat()
    trip_id = _create_trip(auth_client, start=far_start, end=far_end)

    # Climatology placeholder days (real behavior beyond the horizon since
    # get_weather_prediction() now always covers the full trip range) — no
    # sunrise/sunset field on any of them, so still no sunset mention.
    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": (TODAY + timedelta(days=d)).isoformat(), "is_climatology": True,
             "temp_max": None, "temp_min": None}
            for d in (60, 61, 62)
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", MagicMock())

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "sunset" not in prompt.lower()


def test_generate_itinerary_omits_sunset_mention_when_weather_fetch_fails(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    def _raise(*args, **kwargs):
        raise RuntimeError("weather API down")
    monkeypatch.setattr("services.itinerary_service.get_weather_prediction", _raise)

    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    assert response.status_code == 200
    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "sunset" not in prompt.lower()


def test_generate_itinerary_system_prompt_mentions_sunset_for_outdoor_timing(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    system_prompt = mock_client.messages.create.call_args.kwargs["system"]
    assert "sunset" in system_prompt
    assert "8-9pm" in system_prompt


def test_generate_itinerary_system_prompt_asks_for_evening_plan_even_on_indoor_heavy_days(auth_client, monkeypatch):
    # Unlike the sunset-driven sentence in `content` (only present when
    # weather data is available), this general "don't stop by mid-afternoon"
    # instruction lives in the system prompt unconditionally — it must still
    # apply on indoor-heavy or rainy days, where there's no outdoor activity
    # for the sunset guidance to even attach to.
    mock_client = _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    system_prompt = mock_client.messages.create.call_args.kwargs["system"]
    assert "evening plan" in system_prompt
    assert "indoor-heavy or rainy days" in system_prompt


def test_generate_itinerary_fetches_weather_for_far_future_trips_too(auth_client, monkeypatch):
    """Unlike the old horizon-clamped behavior, far-future trips now do get
    a weather fetch — that's what lets climatology days feed the average-
    temperature sentence (see _trip_rule_day_numbers). Today these days come
    back as climatology placeholders (no heavy_rain_warning, temp fields
    None), so this specific trip should neither crash nor add a rain/temp
    sentence — hourly is still skipped, since it has no climatology
    equivalent and the whole range here is beyond the horizon."""
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    far_start = (TODAY + timedelta(days=60)).isoformat()
    far_end = (TODAY + timedelta(days=62)).isoformat()
    trip_id = _create_trip(auth_client, start=far_start, end=far_end)

    mock_weather = MagicMock(return_value=[
        {"date": (TODAY + timedelta(days=d)).isoformat(), "is_climatology": True,
         "temp_max": None, "temp_min": None}
        for d in (60, 61, 62)
    ])
    monkeypatch.setattr("services.itinerary_service.get_weather_prediction", mock_weather)
    mock_hourly = MagicMock()
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", mock_hourly)

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    mock_weather.assert_called_once()
    mock_hourly.assert_not_called()
    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Heavy rain" not in prompt
    assert "average around" not in prompt


def test_generate_itinerary_climatology_day_triggers_heat_steering_with_historical_wording(auth_client, monkeypatch):
    """Unlike the all-None placeholder above, climatology computes a real
    historical temp_max — ExtremeHeatRule should now fire for it, but with
    softer "historically" wording distinct from a real forecast's, not the
    real-forecast sentence."""
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    far_day = (TODAY + timedelta(days=60)).isoformat()
    trip_id = _create_trip(auth_client, start=far_day, end=far_day)

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": far_day, "is_climatology": True, "temp_max": 38.0, "temp_min": 25.0},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", MagicMock())

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "historically not been ideal" in prompt
    assert "strenuous outdoor activities" in prompt
    assert "Day 1 may not be suitable for" not in prompt  # not the real-forecast wording


def test_generate_itinerary_climatology_rain_chance_triggers_historical_rain_wording(auth_client, monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    far_day = (TODAY + timedelta(days=60)).isoformat()
    trip_id = _create_trip(auth_client, start=far_day, end=far_day)

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": far_day, "is_climatology": True, "rain_chance": 75, "temp_max": None, "temp_min": None},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", MagicMock())

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "historically been rainy" in prompt
    assert "Heavy rain is already forecast" not in prompt


def test_generate_itinerary_climatology_day_below_rain_threshold_and_missing_fog_uv_data_stays_silent(
    auth_client, monkeypatch,
):
    """rain_chance below the climatology threshold, and no visibility_km/
    uv_level at all (Open-Meteo's Archive API has neither) — no rain, fog,
    or UV sentence should appear, only wind/heat/cold/beach are ever
    steerable from climatology."""
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    far_day = (TODAY + timedelta(days=60)).isoformat()
    trip_id = _create_trip(auth_client, start=far_day, end=far_day)

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": far_day, "is_climatology": True, "rain_chance": 30,
             "temp_max": 20.0, "temp_min": 10.0, "wind_level": "Calm"},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", MagicMock())

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "rainy" not in prompt.lower()
    assert "viewpoint" not in prompt.lower()  # FogRule's avoid_phrase
    assert "sun-exposed" not in prompt.lower()  # ExtremeUVRule's avoid_phrase


def test_generate_itinerary_mixes_real_and_historical_rain_wording_correctly(auth_client, monkeypatch):
    """A trip straddling the horizon with a real heavy-rain day and a
    climatology rain_chance day should get both sentences, each with the
    right wording for its own source — not conflated into one."""
    mock_client = _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(
        auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=61)).isoformat(),
    )

    monkeypatch.setattr(
        "services.itinerary_service.get_weather_prediction",
        lambda lat, lon, start, end: [
            {"date": TODAY.isoformat(), "is_climatology": False, "heavy_rain_warning": True,
             "heavy_rain_probability": 85.0, "temp_max": 18.0, "temp_min": 10.0},
            {"date": (TODAY + timedelta(days=61)).isoformat(), "is_climatology": True,
             "rain_chance": 80, "temp_max": None, "temp_min": None},
        ],
    )
    monkeypatch.setattr("services.itinerary_service.get_hourly_weather", lambda lat, lon, start, end: [])

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Heavy rain is already forecast for day 1" in prompt
    assert "historically been rainy" in prompt
    assert "62" in prompt  # day number for the climatology-sourced day


def test_generate_itinerary_succeeds_even_when_weather_fetch_fails(auth_client, monkeypatch):
    _mock_claude(monkeypatch)
    monkeypatch.setattr("services.trips_service.geocoding_service.geocode", lambda destination: LONDON_COORDS)
    trip_id = _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=1)).isoformat())

    def _raise(*args, **kwargs):
        raise RuntimeError("weather API down")
    monkeypatch.setattr("services.itinerary_service.get_weather_prediction", _raise)

    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    assert response.status_code == 200
    assert "days" in response.json()


def _generate_one_activity(auth_client, monkeypatch, **trip_kwargs):
    """Generate a real itinerary via the API and return (trip_id, activity_id)
    for its single activity — a real, owned row to PATCH against."""
    _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client, **trip_kwargs)
    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")
    activity_id = response.json()["days"][0]["activities"][0]["id"]
    return trip_id, activity_id


def test_update_activity_requires_auth(client):
    response = client.patch("/api/trips/1/itinerary/activities/1", json={"name": "New Name"})
    assert response.status_code == 401


def test_update_activity_404_for_missing_trip(auth_client):
    response = auth_client.patch(
        "/api/trips/999999/itinerary/activities/1", json={"name": "New Name"},
    )
    assert response.status_code == 404


def test_update_activity_404_for_missing_activity(auth_client, monkeypatch):
    _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)
    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/999999", json={"name": "New Name"},
    )
    assert response.status_code == 404


def test_update_activity_404_for_another_users_activity(auth_client, other_auth_client, monkeypatch):
    trip_id, activity_id = _generate_one_activity(auth_client, monkeypatch)
    response = other_auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json={"name": "Hijacked Activity"},
    )
    assert response.status_code == 404
    # Confirm it wasn't silently applied despite the 404.
    itinerary = auth_client.get(f"/api/trips/{trip_id}/itinerary/").json()
    names = [a["name"] for day in itinerary["days"] for a in day["activities"]]
    assert "Hijacked Activity" not in names


def test_delete_activity_404_for_another_users_activity(auth_client, other_auth_client, monkeypatch):
    trip_id, activity_id = _generate_one_activity(auth_client, monkeypatch)
    response = other_auth_client.delete(f"/api/trips/{trip_id}/itinerary/activities/{activity_id}")
    assert response.status_code == 404
    # Confirm it still exists for its real owner.
    itinerary = auth_client.get(f"/api/trips/{trip_id}/itinerary/").json()
    activity_ids = [a["id"] for day in itinerary["days"] for a in day["activities"]]
    assert activity_id in activity_ids


def test_update_activity_edits_day_time_name_location_and_fixed(auth_client, monkeypatch):
    trip_id, activity_id = _generate_one_activity(
        auth_client, monkeypatch, start="2026-08-01", end="2026-08-03",
    )

    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={
            "day_date": "2026-08-02",
            "time_slot": "14:00 - 16:00",
            "name": "National Gallery",
            "location": "Trafalgar Square",
            "lat": 51.5089,
            "lng": -0.1283,
            "is_fixed": True,
        },
    )
    assert response.status_code == 200

    days = response.json()["days"]
    day = next(d for d in days if d["date"] == "2026-08-02")
    activity = next(a for a in day["activities"] if a["id"] == activity_id)
    assert activity["name"] == "National Gallery"
    assert activity["time_slot"] == "14:00 - 16:00"
    assert activity["location"] == "Trafalgar Square"
    assert activity["lat"] == 51.5089
    assert activity["lng"] == -0.1283
    assert activity["is_fixed"] is True


def test_update_activity_partial_patch_leaves_other_fields_untouched(auth_client, monkeypatch):
    trip_id, activity_id = _generate_one_activity(auth_client, monkeypatch)

    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={"is_fixed": True},
    )
    assert response.status_code == 200

    activity = next(
        a for day in response.json()["days"] for a in day["activities"] if a["id"] == activity_id
    )
    assert activity["is_fixed"] is True
    assert activity["name"] == "British Museum"  # untouched
    assert activity["location"] == "Great Russell St"  # untouched


def test_update_activity_rejects_location_without_matching_lat_lng(auth_client, monkeypatch):
    trip_id, activity_id = _generate_one_activity(auth_client, monkeypatch)

    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={"location": "Trafalgar Square"},  # no lat/lng
    )
    assert response.status_code == 400


def test_update_activity_rejects_day_outside_trip_range(auth_client, monkeypatch):
    trip_id, activity_id = _generate_one_activity(
        auth_client, monkeypatch, start="2026-08-01", end="2026-08-02",
    )

    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={"day_date": "2026-08-10"},
    )
    assert response.status_code == 400


def test_update_activity_resets_swap_state_when_name_changes(auth_client, monkeypatch):
    trip_id, activity_id = _generate_one_activity(auth_client, monkeypatch)

    async def _mark_swapped():
        async with _TestSessionLocal() as db:
            result = await db.execute(select(Activity).where(Activity.id == activity_id))
            activity = result.scalar_one()
            activity.is_swapped = True
            activity.alternate_name = "Science Museum"
            activity.alternate_location = "Exhibition Road"
            activity.swap_reason = "Heavy rain expected (80% chance)"
            await db.commit()
    asyncio.run(_mark_swapped())

    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={"name": "Natural History Museum"},
    )
    assert response.status_code == 200

    activity = next(
        a for day in response.json()["days"] for a in day["activities"] if a["id"] == activity_id
    )
    assert activity["name"] == "Natural History Museum"
    assert activity["is_swapped"] is False
    assert activity["alternate_name"] == ""
    assert activity["alternate_location"] == ""
    assert activity["swap_reason"] == ""


def test_update_activity_does_not_reset_swap_state_when_unrelated_fields_change(auth_client, monkeypatch):
    """Editing the day/time/fixed-state of an already-swapped activity
    shouldn't silently un-swap it — only a name/location edit replaces
    "the current plan" enough to warrant that."""
    trip_id, activity_id = _generate_one_activity(auth_client, monkeypatch)

    async def _mark_swapped():
        async with _TestSessionLocal() as db:
            result = await db.execute(select(Activity).where(Activity.id == activity_id))
            activity = result.scalar_one()
            activity.is_swapped = True
            activity.alternate_name = "Science Museum"
            activity.alternate_location = "Exhibition Road"
            activity.swap_reason = "Heavy rain expected (80% chance)"
            await db.commit()
    asyncio.run(_mark_swapped())

    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={"is_fixed": True},
    )
    assert response.status_code == 200

    activity = next(
        a for day in response.json()["days"] for a in day["activities"] if a["id"] == activity_id
    )
    assert activity["is_swapped"] is True
    assert activity["alternate_name"] == "Science Museum"


def test_update_activity_does_not_reset_swap_state_when_name_location_resubmitted_unchanged(
    auth_client, monkeypatch,
):
    """The edit-activity form always submits name/location pre-filled with
    the currently-displayed value (the alternate, if swapped) — even when
    the user only meant to change something else, like the time slot. That
    shouldn't be treated as a rename just because the keys are present in
    the request; only an *actual* change to what's displayed should reset
    swap state."""
    trip_id, activity_id = _generate_one_activity(auth_client, monkeypatch)

    async def _mark_swapped():
        async with _TestSessionLocal() as db:
            result = await db.execute(select(Activity).where(Activity.id == activity_id))
            activity = result.scalar_one()
            activity.original_categories = ["history_culture"]
            activity.alternate_categories = ["art_museums"]
            activity.is_swapped = True
            activity.alternate_name = "Science Museum"
            activity.alternate_location = "Exhibition Road"
            activity.swap_reason = "Heavy rain expected (80% chance)"
            await db.commit()
    asyncio.run(_mark_swapped())

    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={
            "name": "Science Museum", "location": "Exhibition Road",
            "lat": 51.4978, "lng": -0.1746, "time_slot": "14:00 - 16:00",
        },
    )
    assert response.status_code == 200

    activity = next(
        a for day in response.json()["days"] for a in day["activities"] if a["id"] == activity_id
    )
    assert activity["time_slot"] == "14:00 - 16:00"
    assert activity["is_swapped"] is True
    assert activity["name"] == "British Museum"
    assert activity["original_categories"] == ["history_culture"]
    assert activity["alternate_categories"] == ["art_museums"]
    assert activity["alternate_name"] == "Science Museum"
    assert activity["swap_reason"] == "Heavy rain expected (80% chance)"
    # The original plan must survive — the form resubmits the *alternate* as
    # name/location, and writing that back would erase what revert restores.
    assert activity["name"] != "Science Museum"
    assert activity["location"] != "Exhibition Road"


def _mock_tag_claude(monkeypatch, tags=None):
    """Mocks the same anthropic client create_activity()'s tagging call
    uses, returning the {"weather_sensitivity": [...]} shape (not
    _mock_claude's {"days": [...]} shape — this is a different Claude call)."""
    fake_block = MagicMock(type="text", text=json.dumps({"weather_sensitivity": tags or []}))
    fake_response = MagicMock(content=[fake_block])
    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(return_value=fake_response)
    monkeypatch.setattr("services.itinerary_service.settings.anthropic_api_key", "fake-key")
    monkeypatch.setattr(
        "services.itinerary_service.anthropic.AsyncAnthropic",
        lambda **kwargs: mock_client,
    )
    return mock_client


def _create_activity_payload(**overrides):
    payload = {
        "day_date": "2026-08-01",
        "time_slot": "09:00 - 11:00",
        "name": "British Museum",
        "location": "Great Russell St",
        "lat": 51.5194,
        "lng": -0.1270,
        "type": "indoor",
    }
    payload.update(overrides)
    return payload


def test_create_activity_requires_auth(client):
    response = client.post("/api/trips/1/itinerary/activities", json=_create_activity_payload())
    assert response.status_code == 401


def test_create_activity_404_for_missing_trip(auth_client, monkeypatch):
    _mock_tag_claude(monkeypatch)
    response = auth_client.post(
        "/api/trips/999999/itinerary/activities", json=_create_activity_payload(),
    )
    assert response.status_code == 404


def test_create_activity_rejects_day_outside_trip_range(auth_client, monkeypatch):
    _mock_tag_claude(monkeypatch)
    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-02")

    response = auth_client.post(
        f"/api/trips/{trip_id}/itinerary/activities",
        json=_create_activity_payload(day_date="2026-08-10"),
    )
    assert response.status_code == 400


def test_create_activity_adds_it_to_the_itinerary(auth_client, monkeypatch):
    _mock_tag_claude(monkeypatch, tags=["view_dependent"])
    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-02")

    response = auth_client.post(
        f"/api/trips/{trip_id}/itinerary/activities",
        json=_create_activity_payload(is_fixed=True),
    )
    assert response.status_code == 200

    day = next(d for d in response.json()["days"] if d["date"] == "2026-08-01")
    activity = next(a for a in day["activities"] if a["name"] == "British Museum")
    assert activity["location"] == "Great Russell St"
    assert activity["lat"] == 51.5194
    assert activity["lng"] == -0.1270
    assert activity["type"] == "indoor"
    assert activity["is_fixed"] is True
    assert activity["weather_sensitivity"] == "view_dependent"
    assert activity["is_swapped"] is False


def test_create_activity_defaults_is_fixed_false_when_omitted(auth_client, monkeypatch):
    _mock_tag_claude(monkeypatch)
    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-02")

    response = auth_client.post(
        f"/api/trips/{trip_id}/itinerary/activities", json=_create_activity_payload(),
    )
    assert response.status_code == 200

    activity = _get_activity_by_name(trip_id, "British Museum")
    assert activity.is_fixed is False


def test_create_activity_without_api_key_still_creates_untagged(auth_client, monkeypatch):
    """Claude tagging is best-effort — a missing/failing API key shouldn't
    block adding the activity, it just leaves weather_sensitivity empty."""
    monkeypatch.setattr("services.itinerary_service.settings.anthropic_api_key", "")
    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-02")

    response = auth_client.post(
        f"/api/trips/{trip_id}/itinerary/activities", json=_create_activity_payload(),
    )
    assert response.status_code == 200

    activity = _get_activity_by_name(trip_id, "British Museum")
    assert activity.weather_sensitivity == ""


def test_create_activity_tagging_failure_does_not_block_creation(auth_client, monkeypatch):
    monkeypatch.setattr("services.itinerary_service.settings.anthropic_api_key", "fake-key")

    def _raise(**kwargs):
        raise RuntimeError("Claude API unavailable")
    monkeypatch.setattr("services.itinerary_service.anthropic.AsyncAnthropic", _raise)

    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-02")
    response = auth_client.post(
        f"/api/trips/{trip_id}/itinerary/activities", json=_create_activity_payload(),
    )
    assert response.status_code == 200
    activity = _get_activity_by_name(trip_id, "British Museum")
    assert activity.weather_sensitivity == ""


def test_delete_activity_requires_auth(client):
    response = client.delete("/api/trips/1/itinerary/activities/1")
    assert response.status_code == 401


def test_delete_activity_404_for_missing_trip(auth_client):
    response = auth_client.delete("/api/trips/999999/itinerary/activities/1")
    assert response.status_code == 404


def test_delete_activity_404_for_missing_activity(auth_client):
    trip_id = _create_trip(auth_client)
    response = auth_client.delete(f"/api/trips/{trip_id}/itinerary/activities/999999")
    assert response.status_code == 404


def test_delete_activity_removes_only_that_activity(auth_client, monkeypatch):
    _mock_tag_claude(monkeypatch)
    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-02")
    auth_client.post(
        f"/api/trips/{trip_id}/itinerary/activities",
        json=_create_activity_payload(name="British Museum"),
    )
    auth_client.post(
        f"/api/trips/{trip_id}/itinerary/activities",
        json=_create_activity_payload(name="Tate Modern", location="Bankside"),
    )
    to_delete = _get_activity_by_name(trip_id, "British Museum")

    response = auth_client.delete(f"/api/trips/{trip_id}/itinerary/activities/{to_delete.id}")
    assert response.status_code == 200

    day = next(d for d in response.json()["days"] if d["date"] == "2026-08-01")
    names = [a["name"] for a in day["activities"]]
    assert names == ["Tate Modern"]


def test_delete_activity_last_one_returns_not_generated(auth_client, monkeypatch):
    _mock_tag_claude(monkeypatch)
    trip_id = _create_trip(auth_client, start="2026-08-01", end="2026-08-02")
    auth_client.post(
        f"/api/trips/{trip_id}/itinerary/activities", json=_create_activity_payload(),
    )
    activity = _get_activity_by_name(trip_id, "British Museum")

    response = auth_client.delete(f"/api/trips/{trip_id}/itinerary/activities/{activity.id}")
    assert response.status_code == 200
    assert response.json()["status"] == "not_generated"


def test_generate_with_invalid_override_uses_profile(auth_client, monkeypatch, invalidate_trip_override):
    monkeypatch.setattr("services.geocoding_service.geocode", lambda destination: None)
    monkeypatch.setattr("services.itinerary_service.get_weather_prediction", lambda *args: [])
    trip_id = _create_trip(auth_client)
    auth_client.put("/api/preferences", json={"interests": ["food_drink"]})
    invalidate_trip_override(trip_id)
    claude = _mock_claude(monkeypatch)
    assert "days" in auth_client.post(f"/api/trips/{trip_id}/itinerary/generate").json()
    assert "local food and drink" in claude.messages.create.call_args.kwargs["messages"][0]["content"]


def test_generate_uses_trip_override_and_persists_categories(auth_client, monkeypatch):
    monkeypatch.setattr("services.geocoding_service.geocode", lambda destination: None)
    monkeypatch.setattr("services.itinerary_service.get_weather_prediction", lambda *args: [])
    trip_id = _create_trip(auth_client)
    url = f"/api/trips/{trip_id}"
    auth_client.put("/api/preferences", json={"interests": ["nightlife"]})
    auth_client.put(url + "/preferences", json={"interests": ["food_drink"]})
    claude = _mock_claude(monkeypatch, {"days": [{"activities": [
        {"name": "Market", "type": "indoor", "location": "Market Hall", "time_slot": "11:00",
         "categories": ["food_drink", "shopping", "food_drink"]},
        {"name": "Walk", "type": "outdoor", "location": "River", "time_slot": "14:00",
         "categories": "invalid"},
    ]}]})
    result = auth_client.post(url + "/itinerary/generate").json()
    prompt = claude.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "local food and drink" in prompt and "nightlife" not in prompt
    market, walk = result["days"][0]["activities"]
    assert market["original_categories"] == ["food_drink", "shopping"]
    assert market["alternate_categories"] is None and walk["original_categories"] is None
    edited = auth_client.patch(url + f"/itinerary/activities/{market['id']}", json={"name": "Bookshop"})
    assert edited.json()["days"][0]["activities"][0]["original_categories"] is None

# ---------------------------------------------------------------------------
# Accepting / rejecting a suggested weather swap
# ---------------------------------------------------------------------------

def _swap_trip(auth_client):
    """A trip whose days are today/tomorrow — accept/reject refuse activities
    whose day has already passed, so the fixed 2026-08 dates used elsewhere
    in this file can't be used here."""
    return _create_trip(auth_client, start=TODAY.isoformat(), end=(TODAY + timedelta(days=2)).isoformat())


_HISTORY_IDS = {}  # activity_id -> its seeded history row id (survives deleting the activity)


def _seed_swap_activity(trip_id, swap_status="pending", attempts=1, **overrides):
    """Insert an outdoor activity in the given swap state, plus the matching
    swap_suggestions row. "pending" carries a Claude-style suggestion (indoor
    British Museum); "accepted" is the same suggestion already applied."""
    fields = dict(
        trip_id=trip_id, day_date=TODAY, name="Hyde Park Walk", type="outdoor",
        time_slot="10:00 - 12:00", location="Hyde Park", lat=51.5073, lng=-0.1657,
        swap_status=swap_status,
    )
    if swap_status:
        fields.update(
            alternate_name="British Museum", alternate_location="Great Russell St",
            alternate_lat=51.5194, alternate_lng=-0.1270, alternate_type="indoor",
            swap_reason="Heavy rain expected (80% chance)", swap_attempts=attempts,
        )
    if swap_status == "accepted":
        fields.update(is_swapped=True, type="indoor", lat=51.5194, lng=-0.1270,
                      original_lat=51.5073, original_lng=-0.1657)
    fields.update(overrides)

    async def _inner():
        async with _TestSessionLocal() as db:
            activity = Activity(**fields)
            db.add(activity)
            await db.flush()
            if swap_status:
                trip = await db.get(Trip, trip_id)
                history = SwapSuggestion(
                    user_id=trip.user_id, trip_id=trip_id, activity_id=activity.id,
                    destination=trip.destination or "", day_date=activity.day_date,
                    time_slot=activity.time_slot, original_name=activity.name,
                    original_location=activity.location, original_type="outdoor",
                    alternate_name="British Museum", alternate_location="Great Russell St",
                    alternate_type="indoor", reason="Heavy rain expected (80% chance)",
                    rule_id="rain", score=90.0, model="claude-haiku-4-5",
                    attempt_number=attempts, source="auto", outcome=swap_status,
                )
                db.add(history)
                await db.flush()
                _HISTORY_IDS[activity.id] = history.id
            await db.commit()
            return activity.id
    return asyncio.run(_inner())


def _get_activity_row(activity_id):
    async def _inner():
        async with _TestSessionLocal() as db:
            result = await db.execute(select(Activity).where(Activity.id == activity_id))
            return result.scalar_one_or_none()
    return asyncio.run(_inner())


def _api_activity(itinerary, activity_id):
    return next(a for day in itinerary["days"] for a in day["activities"] if a["id"] == activity_id)


def _swap_url(trip_id, activity_id, action):
    return f"/api/trips/{trip_id}/itinerary/activities/{activity_id}/swap/{action}"


@pytest.mark.parametrize("action", ["accept", "reject"])
def test_swap_response_requires_auth(client, action):
    assert client.post(_swap_url(1, 1, action)).status_code == 401


@pytest.mark.parametrize("action", ["accept", "reject"])
def test_swap_response_404_for_missing_trip(auth_client, action):
    assert auth_client.post(_swap_url(999999, 1, action)).status_code == 404


@pytest.mark.parametrize("action", ["accept", "reject"])
def test_swap_response_404_for_missing_activity(auth_client, action):
    trip_id = _swap_trip(auth_client)
    assert auth_client.post(_swap_url(trip_id, 999999, action)).status_code == 404


@pytest.mark.parametrize("action", ["accept", "reject"])
def test_swap_response_404_for_another_users_trip(auth_client, other_auth_client, action):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    response = other_auth_client.post(_swap_url(trip_id, activity_id, action))

    assert response.status_code == 404
    assert _get_activity_row(activity_id).swap_status == "pending"


def test_accept_swap_updates_the_itinerary(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    response = auth_client.post(_swap_url(trip_id, activity_id, "accept"))

    assert response.status_code == 200
    activity = _api_activity(response.json(), activity_id)
    assert activity["swap_status"] == "accepted"
    assert activity["is_swapped"] is True
    assert activity["alternate_name"] == "British Museum"
    assert activity["type"] == "indoor"
    assert (activity["lat"], activity["lng"]) == (51.5194, -0.1270)
    # Same day and slot — a swap substitutes in place.
    assert activity["time_slot"] == "10:00 - 12:00"
    row = _get_activity_row(activity_id)
    assert row.swap_resolved_at is not None
    assert (row.original_lat, row.original_lng) == (51.5073, -0.1657)


def test_reject_swap_keeps_the_original_plan(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    response = auth_client.post(_swap_url(trip_id, activity_id, "reject"))

    assert response.status_code == 200
    activity = _api_activity(response.json(), activity_id)
    assert activity["swap_status"] == "rejected"
    assert activity["is_swapped"] is False
    assert activity["type"] == "outdoor"
    assert (activity["lat"], activity["lng"]) == (51.5073, -0.1657)
    assert _get_activity_row(activity_id).swap_resolved_at is not None


# (state the activity starts in, action) -> (HTTP status, swap_status after).
# Repeating the action that already happened is a no-op 200 (a double-click or
# retry must not error); a conflicting action, or one with nothing pending, is
# a 409 that leaves the row untouched.
@pytest.mark.parametrize("start, action, expected_code, expected_status", [
    ("",         "accept", 409, ""),
    ("",         "reject", 409, ""),
    ("pending",  "accept", 200, "accepted"),
    ("pending",  "reject", 200, "rejected"),
    ("accepted", "accept", 200, "accepted"),
    ("accepted", "reject", 409, "accepted"),
    ("rejected", "reject", 200, "rejected"),
    ("rejected", "accept", 409, "rejected"),
])
def test_swap_response_state_transitions(auth_client, start, action, expected_code, expected_status):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status=start)

    response = auth_client.post(_swap_url(trip_id, activity_id, action))

    assert response.status_code == expected_code
    assert _get_activity_row(activity_id).swap_status == expected_status


def test_repeated_accept_does_not_re_apply_the_swap(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    auth_client.post(_swap_url(trip_id, activity_id, "accept"))
    first = _get_activity_row(activity_id)
    response = auth_client.post(_swap_url(trip_id, activity_id, "accept"))
    second = _get_activity_row(activity_id)

    assert response.status_code == 200
    # A second apply would stash the alternate's coordinates as the "original".
    assert (second.original_lat, second.original_lng) == (51.5073, -0.1657)
    assert second.swapped_at == first.swapped_at


@pytest.mark.parametrize("action", ["accept", "reject"])
def test_swap_response_409_when_the_day_has_passed(auth_client, action):
    trip_id = _create_trip(auth_client)  # 2026-08-01..02, already in the past
    activity_id = _seed_swap_activity(trip_id, day_date=date(2026, 8, 1))

    response = auth_client.post(_swap_url(trip_id, activity_id, action))

    assert response.status_code == 409
    assert _get_activity_row(activity_id).swap_status == "pending"


@pytest.mark.parametrize("action", ["accept", "reject"])
def test_swap_response_409_for_a_fixed_activity(auth_client, action):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, is_fixed=True)

    response = auth_client.post(_swap_url(trip_id, activity_id, action))

    assert response.status_code == 409
    assert _get_activity_row(activity_id).swap_status == "pending"


def test_get_itinerary_exposes_swap_status_and_the_pending_alternate(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    activity = _api_activity(auth_client.get(f"/api/trips/{trip_id}/itinerary/").json(), activity_id)

    assert activity["swap_status"] == "pending"
    assert activity["is_swapped"] is False
    assert activity["alternate_name"] == "British Museum"
    assert activity["alternate_location"] == "Great Russell St"
    assert activity["swap_reason"] == "Heavy rain expected (80% chance)"


def test_editing_a_pending_activity_withdraws_the_suggestion(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json={"name": "Kew Gardens"},
    )

    assert response.status_code == 200
    activity = _api_activity(response.json(), activity_id)
    assert activity["name"] == "Kew Gardens"
    assert activity["swap_status"] == ""
    assert activity["alternate_name"] == ""
    # ...so Accept now has nothing to apply.
    assert auth_client.post(_swap_url(trip_id, activity_id, "accept")).status_code == 409


def test_editing_a_rejected_activity_allows_a_fresh_suggestion_later(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status="rejected")

    auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json={"name": "Kew Gardens"},
    )

    row = _get_activity_row(activity_id)
    assert row.swap_status == ""  # "declined" described the old plan, not this one
    assert row.alternate_name == ""


def test_editing_an_accepted_swap_clears_the_outcome(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status="accepted")

    auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json={"name": "Kew Gardens"},
    )

    row = _get_activity_row(activity_id)
    assert row.is_swapped is False
    assert row.swap_status == ""
    assert row.swapped_at is None
    assert (row.original_lat, row.original_lng) == (None, None)


def test_editing_unrelated_fields_keeps_a_pending_suggestion(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    # The edit form resubmits the time even when it didn't change; only a new time
    # withdraws a suggestion (see the parametrized moving test below).
    response = auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={"time_slot": "10:00 - 12:00", "is_fixed": False},
    )
    assert response.status_code == 200

    row = _get_activity_row(activity_id)
    assert row.swap_status == "pending"
    assert row.alternate_name == "British Museum"


def test_marking_a_pending_activity_fixed_withdraws_the_suggestion(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json={"is_fixed": True},
    )

    row = _get_activity_row(activity_id)
    assert row.is_fixed is True
    assert row.swap_status == ""


def test_regenerating_the_itinerary_discards_a_pending_suggestion(auth_client, monkeypatch):
    _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, day_date=date(2026, 8, 1))

    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    assert response.status_code == 200
    assert _get_activity_row(activity_id) is None
    # Accept on the discarded suggestion fails cleanly instead of resurrecting it.
    assert auth_client.post(_swap_url(trip_id, activity_id, "accept")).status_code == 404


def _mock_another(monkeypatch, alternate=None, side_effect=None):
    alternate = alternate or {
        "name": "Science Museum", "location": "Exhibition Rd",
        "lat": 51.4978, "lng": -0.1745, "type": "indoor",
    }
    mock = AsyncMock(return_value=alternate, side_effect=side_effect)
    monkeypatch.setattr("services.itinerary_service.swap_service.find_alternative_activity", mock)
    return mock


# ---------------------------------------------------------------------------
# swap_suggestions history: the user's outcome is recorded per attempt
# ---------------------------------------------------------------------------

def test_accept_and_reject_record_the_outcome_in_history(auth_client):
    trip_id = _swap_trip(auth_client)
    accepted_id = _seed_swap_activity(trip_id, name="Walk A")
    rejected_id = _seed_swap_activity(trip_id, name="Walk B")

    auth_client.post(_swap_url(trip_id, accepted_id, "accept"))
    auth_client.post(_swap_url(trip_id, rejected_id, "reject"))

    accepted, rejected = history_rows(accepted_id)[0], history_rows(rejected_id)[0]
    assert accepted.outcome == "accepted" and accepted.resolved_at is not None
    assert rejected.outcome == "rejected" and rejected.resolved_at is not None


# ---------------------------------------------------------------------------
# "Suggest again" — bring a rejected suggestion back
# ---------------------------------------------------------------------------

def test_reopen_requires_auth(client):
    assert client.post(_swap_url(1, 1, "reopen")).status_code == 401


def test_reopen_404s(auth_client, other_auth_client):
    assert auth_client.post(_swap_url(999999, 1, "reopen")).status_code == 404
    trip_id = _swap_trip(auth_client)
    assert auth_client.post(_swap_url(trip_id, 999999, "reopen")).status_code == 404
    activity_id = _seed_swap_activity(trip_id, swap_status="rejected")
    assert other_auth_client.post(_swap_url(trip_id, activity_id, "reopen")).status_code == 404
    assert _get_activity_row(activity_id).swap_status == "rejected"


@pytest.mark.parametrize("start, expected_code, expected_status", [
    ("",         409, ""),
    ("pending",  200, "pending"),    # already pending: a no-op, not an error
    ("accepted", 409, "accepted"),
    ("rejected", 200, "pending"),
])
def test_reopen_state_transitions(auth_client, start, expected_code, expected_status):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status=start)

    response = auth_client.post(_swap_url(trip_id, activity_id, "reopen"))

    assert response.status_code == expected_code
    assert _get_activity_row(activity_id).swap_status == expected_status


def test_reopen_brings_the_same_suggestion_back_without_calling_claude(auth_client, monkeypatch):
    mock_find = _mock_another(monkeypatch)
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)
    auth_client.post(_swap_url(trip_id, activity_id, "reject"))

    response = auth_client.post(_swap_url(trip_id, activity_id, "reopen"))

    assert response.status_code == 200
    activity = _api_activity(response.json(), activity_id)
    assert activity["swap_status"] == "pending"
    assert activity["alternate_name"] == "British Museum"
    mock_find.assert_not_called()
    row = _get_activity_row(activity_id)
    assert row.swap_resolved_at is None
    # The same history row went rejected -> pending, remembering the change of mind.
    rows = history_rows(activity_id)
    assert len(rows) == 1
    assert (rows[0].outcome, rows[0].reopened_count, rows[0].resolved_at) == ("pending", 1, None)


def test_reopened_suggestion_can_then_be_accepted(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)
    auth_client.post(_swap_url(trip_id, activity_id, "reject"))
    auth_client.post(_swap_url(trip_id, activity_id, "reopen"))

    response = auth_client.post(_swap_url(trip_id, activity_id, "accept"))

    assert response.status_code == 200
    assert _get_activity_row(activity_id).is_swapped is True
    row = history_rows(activity_id)[0]
    assert (row.outcome, row.reopened_count) == ("accepted", 1)


@pytest.mark.parametrize("overrides", [
    {"day_date": date(2026, 8, 1)},   # the day has passed
    {"is_fixed": True},
])
def test_reopen_409_when_the_day_has_passed_or_the_activity_is_fixed(auth_client, overrides):
    trip_id = _create_trip(auth_client)  # 2026-08-01..02, already in the past
    activity_id = _seed_swap_activity(trip_id, swap_status="rejected", **{"day_date": date(2026, 8, 2), **overrides})

    assert auth_client.post(_swap_url(trip_id, activity_id, "reopen")).status_code == 409
    assert _get_activity_row(activity_id).swap_status == "rejected"


# ---------------------------------------------------------------------------
# "Suggest another" — ask Claude for a different venue (max 3 attempts)
# ---------------------------------------------------------------------------

def test_another_requires_auth(client):
    assert client.post(_swap_url(1, 1, "another")).status_code == 401


def test_another_404s(auth_client, other_auth_client, monkeypatch):
    mock_find = _mock_another(monkeypatch)
    assert auth_client.post(_swap_url(999999, 1, "another")).status_code == 404
    trip_id = _swap_trip(auth_client)
    assert auth_client.post(_swap_url(trip_id, 999999, "another")).status_code == 404
    activity_id = _seed_swap_activity(trip_id)
    assert other_auth_client.post(_swap_url(trip_id, activity_id, "another")).status_code == 404
    mock_find.assert_not_called()
    assert _get_activity_row(activity_id).alternate_name == "British Museum"


def test_another_replaces_the_pending_suggestion_and_records_the_new_attempt(auth_client, monkeypatch):
    mock_find = _mock_another(monkeypatch)
    trip_id = _swap_trip(auth_client)
    auth_client.put(f"/api/trips/{trip_id}/preferences", json={"interests": ["architecture"]})
    activity_id = _seed_swap_activity(trip_id)
    _seed_swap_activity(trip_id, swap_status="", name="Tate Modern Visit", type="indoor")

    response = auth_client.post(_swap_url(trip_id, activity_id, "another"))

    assert response.status_code == 200
    activity = _api_activity(response.json(), activity_id)
    assert activity["swap_status"] == "pending"
    assert activity["alternate_name"] == "Science Museum"
    assert activity["alternate_location"] == "Exhibition Rd"
    assert activity["swap_attempts"] == 2
    assert activity["can_suggest_another"] is True
    # Still just a suggestion: the live plan hasn't moved.
    assert (activity["type"], activity["lat"], activity["lng"]) == ("outdoor", 51.5073, -0.1657)

    # Claude was told about the weather reason, and never to repeat a venue
    # already offered for this activity or planned elsewhere on the trip.
    args, kwargs = mock_find.call_args
    assert args[2] == "Heavy rain expected (80% chance)"
    # ...and which venues the traveler already turned down, so the prompt can say so.
    assert kwargs["preferences"].interests == ["architecture"]
    assert kwargs["declined_names"] == ["British Museum"]
    assert {"British Museum", "Tate Modern Visit", "Hyde Park Walk"} <= set(kwargs["exclude_names"])

    first, second = history_rows(activity_id)
    assert (first.attempt_number, first.alternate_name, first.outcome) == (1, "British Museum", "replaced")
    assert first.resolved_at is not None
    assert (second.attempt_number, second.alternate_name, second.outcome, second.source) == (
        2, "Science Museum", "pending", "user",
    )
    # The weather trigger carries over to the new attempt.
    assert (second.rule_id, second.reason) == ("rain", "Heavy rain expected (80% chance)")
    assert second.original_name == "Hyde Park Walk"

    # ...and the new suggestion can be accepted like any other.
    auth_client.post(_swap_url(trip_id, activity_id, "accept"))
    final = history_rows(activity_id)
    assert [r.outcome for r in final] == ["replaced", "accepted"]
    assert _get_activity_row(activity_id).alternate_name == "Science Museum"
    assert (_get_activity_row(activity_id).lat, _get_activity_row(activity_id).lng) == (51.4978, -0.1745)


def test_another_is_capped_at_three_attempts(auth_client, monkeypatch):
    names = iter(["Science Museum", "Natural History Museum", "V&A Museum"])
    mock_find = _mock_another(monkeypatch, side_effect=lambda *a, **k: {
        "name": next(names), "location": "South Kensington", "lat": 51.49, "lng": -0.17, "type": "indoor",
    })
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)  # attempt 1

    assert auth_client.post(_swap_url(trip_id, activity_id, "another")).status_code == 200  # attempt 2
    third = auth_client.post(_swap_url(trip_id, activity_id, "another"))                    # attempt 3
    assert third.status_code == 200
    assert _api_activity(third.json(), activity_id)["can_suggest_another"] is False

    fourth = auth_client.post(_swap_url(trip_id, activity_id, "another"))
    assert fourth.status_code == 409
    assert mock_find.call_count == 2  # the 4th request never reached Claude
    rows = history_rows(activity_id)
    assert [(r.attempt_number, r.outcome) for r in rows] == [(1, "replaced"), (2, "replaced"), (3, "pending")]
    assert _get_activity_row(activity_id).swap_attempts == 3
    # The third offer can still be accepted or rejected.
    assert auth_client.post(_swap_url(trip_id, activity_id, "reject")).status_code == 200


def test_another_excludes_every_venue_already_offered_for_the_activity(auth_client, monkeypatch):
    mock_find = _mock_another(monkeypatch)
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    auth_client.post(_swap_url(trip_id, activity_id, "another"))   # offers Science Museum
    mock_find.return_value = {
        "name": "V&A Museum", "location": "Cromwell Rd", "lat": 51.49, "lng": -0.17, "type": "indoor",
    }
    auth_client.post(_swap_url(trip_id, activity_id, "another"))

    excluded = set(mock_find.call_args.kwargs["exclude_names"])
    assert {"British Museum", "Science Museum"} <= excluded


@pytest.mark.parametrize("start", ["", "accepted", "rejected"])
def test_another_409_unless_the_suggestion_is_pending(auth_client, monkeypatch, start):
    mock_find = _mock_another(monkeypatch)
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status=start)

    response = auth_client.post(_swap_url(trip_id, activity_id, "another"))

    assert response.status_code == 409
    mock_find.assert_not_called()
    assert _get_activity_row(activity_id).swap_status == start


@pytest.mark.parametrize("overrides", [
    {"day_date": date(2026, 8, 2)},   # the day has passed
    {"is_fixed": True},
])
def test_another_409_when_the_day_has_passed_or_the_activity_is_fixed(auth_client, monkeypatch, overrides):
    mock_find = _mock_another(monkeypatch)
    trip_id = _create_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, **{"day_date": date(2026, 8, 2), **overrides})

    assert auth_client.post(_swap_url(trip_id, activity_id, "another")).status_code == 409
    mock_find.assert_not_called()


def test_another_keeps_the_existing_suggestion_when_claude_fails(auth_client, monkeypatch):
    _mock_another(monkeypatch, side_effect=RuntimeError("Claude down"))
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    response = auth_client.post(_swap_url(trip_id, activity_id, "another"))

    assert response.status_code == 502
    assert "try again" in response.json()["detail"].lower()
    row = _get_activity_row(activity_id)
    assert (row.swap_status, row.alternate_name, row.swap_attempts) == ("pending", "British Museum", 1)
    # A failed attempt isn't counted and leaves no stray history.
    rows = history_rows(activity_id)
    assert [(r.attempt_number, r.outcome) for r in rows] == [(1, "pending")]


def test_another_409_if_the_suggestion_changed_while_claude_was_thinking(auth_client, monkeypatch):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    async def _user_rejects_meanwhile(*args, **kwargs):
        # Another tab rejects the suggestion while this request waits on Claude.
        async with _TestSessionLocal() as db:
            result = await db.execute(select(Activity).where(Activity.id == activity_id))
            result.scalar_one().swap_status = "rejected"
            await db.commit()
        return {"name": "Science Museum", "location": "Exhibition Rd", "lat": 51.49, "lng": -0.17, "type": "indoor"}

    monkeypatch.setattr(
        "services.itinerary_service.swap_service.find_alternative_activity",
        AsyncMock(side_effect=_user_rejects_meanwhile),
    )

    response = auth_client.post(_swap_url(trip_id, activity_id, "another"))

    assert response.status_code == 409
    row = _get_activity_row(activity_id)
    assert (row.swap_status, row.alternate_name, row.swap_attempts) == ("rejected", "British Museum", 1)
    assert len(history_rows(activity_id)) == 1


def test_get_itinerary_exposes_attempt_info(auth_client):
    trip_id = _swap_trip(auth_client)
    pending = _seed_swap_activity(trip_id, attempts=2, name="Walk A")
    capped = _seed_swap_activity(trip_id, attempts=3, name="Walk B")
    rejected = _seed_swap_activity(trip_id, swap_status="rejected", name="Walk C")
    itinerary = auth_client.get(f"/api/trips/{trip_id}/itinerary/").json()

    a, b, c = (_api_activity(itinerary, i) for i in (pending, capped, rejected))
    assert (a["swap_attempts"], a["swap_attempts_max"], a["can_suggest_another"]) == (2, 3, True)
    assert (b["swap_attempts"], b["can_suggest_another"]) == (3, False)
    assert c["can_suggest_another"] is False  # only a pending suggestion can ask for another


# ---------------------------------------------------------------------------
# History is closed out (never left "pending") when the activity goes away
# ---------------------------------------------------------------------------

def test_editing_a_pending_activity_marks_its_history_discarded(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    auth_client.patch(f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json={"name": "Kew Gardens"})

    row = history_rows(activity_id)[0]
    assert (row.outcome, row.alternate_name) == ("discarded", "British Museum")
    assert row.resolved_at is not None
    assert _get_activity_row(activity_id).swap_attempts == 0  # next suggestion starts a fresh cycle


def test_marking_a_pending_activity_fixed_marks_its_history_discarded(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    auth_client.patch(f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json={"is_fixed": True})

    assert history_rows(activity_id)[0].outcome == "discarded"


def test_deleting_an_activity_keeps_its_history_as_discarded(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)
    history_id = _HISTORY_IDS[activity_id]

    assert auth_client.delete(f"/api/trips/{trip_id}/itinerary/activities/{activity_id}").status_code == 200

    row = history_rows(row_id=history_id)[0]
    assert row.outcome == "discarded"
    assert row.activity_id is None  # SET NULL — the record outlives the activity
    assert (row.original_name, row.alternate_name) == ("Hyde Park Walk", "British Museum")


def test_regenerating_discards_pending_history_but_keeps_fixed_activities_untouched(auth_client, monkeypatch):
    _mock_claude(monkeypatch)
    trip_id = _create_trip(auth_client)
    loose = _seed_swap_activity(trip_id, day_date=date(2026, 8, 1), name="Loose Walk")
    fixed = _seed_swap_activity(trip_id, day_date=date(2026, 8, 1), name="Booked Tour", is_fixed=True)
    loose_history = _HISTORY_IDS[loose]

    auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")

    assert history_rows(row_id=loose_history)[0].outcome == "discarded"
    assert history_rows(fixed)[0].outcome == "pending"  # fixed rows survive a regenerate


def test_deleting_a_trip_keeps_history_as_discarded(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)
    history_id = _HISTORY_IDS[activity_id]

    assert auth_client.delete(f"/api/trips/{trip_id}").status_code == 204

    row = history_rows(row_id=history_id)[0]
    assert row.outcome == "discarded"
    assert (row.trip_id, row.activity_id) == (None, None)
    assert row.destination is not None and row.original_name == "Hyde Park Walk"


def test_another_rejects_a_repeat_of_an_already_offered_venue(auth_client, monkeypatch):
    # Claude is told not to repeat a venue, but if it does anyway (even with
    # different capitalisation) the user must not see the same place offered
    # again as "another" — fail instead, and don't count an attempt.
    _mock_another(monkeypatch, alternate={
        "name": "british museum ", "location": "Great Russell St", "lat": 51.5194, "lng": -0.127, "type": "indoor",
    })
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    response = auth_client.post(_swap_url(trip_id, activity_id, "another"))

    assert response.status_code == 502
    row = _get_activity_row(activity_id)
    assert (row.swap_status, row.alternate_name, row.swap_attempts) == ("pending", "British Museum", 1)
    assert [(r.attempt_number, r.outcome) for r in history_rows(activity_id)] == [(1, "pending")]


# (state, the edit) -> the swap_status that remains. A change of *day* resets a
# pending/rejected suggestion (the weather it was about is gone). A change of *time*
# resets only a pending one (its venue was checked as open for the old slot); a declined
# one stays declined. Re-saving the same day or time leaves everything alone, and an
# accepted swap is the user's choice so it moves with the activity.
@pytest.mark.parametrize("start, patch, expected_status", [
    ("pending",  {"day_date": (TODAY + timedelta(days=1)).isoformat()}, ""),
    ("rejected", {"day_date": (TODAY + timedelta(days=1)).isoformat()}, ""),
    ("accepted", {"day_date": (TODAY + timedelta(days=1)).isoformat()}, "accepted"),
    ("pending",  {"day_date": TODAY.isoformat()},                       "pending"),
    ("rejected", {"time_slot": "14:00 - 16:00"},                        "rejected"),
    ("pending",  {"time_slot": "14:00 - 16:00"},                        ""),
    ("pending",  {"time_slot": "10:00 - 12:00"},                        "pending"),  # same time re-saved
    ("accepted", {"time_slot": "14:00 - 16:00"},                        "accepted"),
])
def test_moving_an_activity_to_another_day_resets_a_stale_suggestion(auth_client, start, patch, expected_status):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, swap_status=start)

    response = auth_client.patch(f"/api/trips/{trip_id}/itinerary/activities/{activity_id}", json=patch)

    assert response.status_code == 200
    assert _get_activity_row(activity_id).swap_status == expected_status


def test_moving_a_pending_activity_to_another_day_marks_its_history_discarded(auth_client):
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id)

    auth_client.patch(
        f"/api/trips/{trip_id}/itinerary/activities/{activity_id}",
        json={"day_date": (TODAY + timedelta(days=1)).isoformat()},
    )

    assert history_rows(activity_id)[0].outcome == "discarded"


def test_another_also_excludes_venues_pending_on_other_activities(auth_client, monkeypatch):
    mock_find = _mock_another(monkeypatch)
    trip_id = _swap_trip(auth_client)
    activity_id = _seed_swap_activity(trip_id, name="Walk A")
    _seed_swap_activity(
        trip_id, name="Walk B", alternate_name="Natural History Museum",
    )

    auth_client.post(_swap_url(trip_id, activity_id, "another"))

    assert "Natural History Museum" in mock_find.call_args.kwargs["exclude_names"]


def test_reopen_resolves_the_newest_history_row_even_when_an_older_cycle_had_a_higher_attempt_number(auth_client):
    """attempt_number restarts at 1 whenever a suggestion cycle is cleared, so
    ordering by it would reopen (and later accept) the *old* cycle's row."""
    trip_id = _swap_trip(auth_client)
    # An earlier cycle that ran to attempt 3 and was rejected, then cleared...
    activity_id = _seed_swap_activity(trip_id, swap_status="rejected", attempts=3)

    async def _add_newer_cycle_row():
        async with _TestSessionLocal() as db:
            old = (await db.execute(
                select(SwapSuggestion).where(SwapSuggestion.activity_id == activity_id)
            )).scalar_one()
            db.add(SwapSuggestion(
                user_id=old.user_id, trip_id=old.trip_id, activity_id=activity_id,
                destination=old.destination, day_date=old.day_date, time_slot=old.time_slot,
                original_name=old.original_name, original_location=old.original_location,
                original_type=old.original_type, alternate_name="Tate Modern",
                alternate_location="Bankside", alternate_type="indoor", reason=old.reason,
                rule_id="rain", score=90.0, model="claude-haiku-4-5",
                attempt_number=1, source="auto", outcome="rejected",
            ))
            await db.commit()
    # ...then a newer cycle, whose attempt 1 was also rejected.
    asyncio.run(_add_newer_cycle_row())

    assert auth_client.post(_swap_url(trip_id, activity_id, "reopen")).status_code == 200
    assert auth_client.post(_swap_url(trip_id, activity_id, "accept")).status_code == 200

    newer, older = history_rows(activity_id)  # ordered by attempt_number: 1, then 3
    assert (newer.alternate_name, newer.outcome, newer.reopened_count) == ("Tate Modern", "accepted", 1)
    assert (older.attempt_number, older.outcome, older.reopened_count) == (3, "rejected", 0)
