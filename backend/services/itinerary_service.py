import json
import statistics
from datetime import date, datetime, timedelta

import anthropic
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.activity import Activity
from models.trip import Trip
from schemas.itinerary import CreateActivityRequest, UpdateActivityRequest
from services import activity_validation, geocoding_service, itinerary_places, place_check, swap_history, swap_service
from services.personalisation_constants import CATEGORY_SCHEMA, activity_categories
from services.personalisation_prompt import build_preference_prompt
from services.personalisation_service import resolve_trip_preferences
from services.weather_rules import ACTIVE_RULES, RainRule
from services.weather_service import (
    FORECAST_HORIZON_DAYS,
    get_hourly_weather,
    get_weather_prediction,
)

MODEL = "claude-haiku-4-5"

# How close a trip's daily sunrise/sunset times need to be (in minutes) to be
# summarized as one representative value instead of an earliest-latest range.
SUN_TIME_DRIFT_THRESHOLD_MINUTES = 30

ITINERARY_SCHEMA = {
    "type": "object",
    "properties": {
        "days": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "activities": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "categories": CATEGORY_SCHEMA,
                                "name": {"type": "string"},
                                "type": {"type": "string", "enum": ["indoor", "outdoor"]},
                                "time_slot": {"type": "string"},
                                "location": {"type": "string"},
                                "description": {"type": "string"},
                                "lat": {"type": "number"},
                                "lng": {"type": "number"},
                                "weather_sensitivity": {
                                    "type": "array",
                                    "items": {
                                        "type": "string",
                                        "enum": ["view_dependent", "wind_exposed", "strenuous_outdoor", "beach"],
                                    },
                                },
                            },
                            "required": [
                                "name", "type", "time_slot", "location", "description",
                                "lat", "lng", "weather_sensitivity", "categories",
                            ],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["activities"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["days"],
    "additionalProperties": False,
}

TAG_SCHEMA = {
    "type": "object",
    "properties": {
        "weather_sensitivity": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": ["view_dependent", "wind_exposed", "strenuous_outdoor", "beach"],
            },
        },
    },
    "required": ["weather_sensitivity"],
    "additionalProperties": False,
}

# Shared between generate_itinerary()'s per-trip prompt and
# _tag_weather_sensitivity()'s single-activity call, so a manually-added
# activity is judged by the exact same bar as an AI-generated one — without
# this, the narrower/looser wording of two independently-written prompts
# would drift apart (e.g. a generic "the point is a view" phrasing reads
# landmarks like Big Ben or Tower Bridge as view_dependent just because
# they're sightseeing stops, when the original intent was specifically
# distant vistas/viewpoints that fog would ruin, not any looked-at landmark).
WEATHER_SENSITIVITY_GUIDANCE = (
    'Use "view_dependent" only when the activity\'s main point is a distant '
    "view or vista that bad visibility would ruin (e.g. a mountain "
    "viewpoint, a rooftop observation deck, a scenic clifftop) — not just "
    "any outdoor sightseeing, and not a landmark that's simply looked at or "
    'photographed up close (e.g. Big Ben, Tower Bridge). Use "wind_exposed" '
    'only for activities on open water or suspended/exposed transport '
    "transport (e.g. a boat cruise, a cable car, a hot air balloon) — not a "
    'regular outdoor walk. Use "strenuous_outdoor" only for genuinely '
    "physically demanding activities done mostly outdoors (e.g. a "
    "multi-hour hiking trail, a steep uphill walking tour) — not a short "
    'stroll. Use "beach" only for literal beach or open-water swimming '
    "activities. An activity can have multiple tags (a coastal hike could "
    'be both "strenuous_outdoor" and "view_dependent") or none — a museum '
    "visit, an indoor market, or a flat city walking tour touching none of "
    "these should get an empty list, not a defensive guess."
)


def _summarize_sun_times(times: list[str], threshold_minutes: int = SUN_TIME_DRIFT_THRESHOLD_MINUTES) -> str:
    """Collapse a trip's daily sunrise or sunset times (each '%I:%M %p') into
    one representative value when they're all close together, or an explicit
    earliest-latest range when they drift apart across a longer trip."""
    ordered = sorted(times, key=lambda t: datetime.strptime(t, "%I:%M %p"))
    earliest, latest = ordered[0], ordered[-1]
    spread = datetime.strptime(latest, "%I:%M %p") - datetime.strptime(earliest, "%I:%M %p")
    if spread <= timedelta(minutes=threshold_minutes):
        return f"around {earliest}"
    return f"between {earliest} and {latest}"


def _day_phrase(day_numbers: list[int]) -> tuple[str, str, str]:
    """(comma-joined day list, "day"/"days", "that day"/"those days") for a
    non-empty list of 1-indexed day numbers — the same pluralization used
    across every rule-steering sentence below."""
    day_list = ", ".join(str(n) for n in day_numbers)
    day_word = "day" if len(day_numbers) == 1 else "days"
    that_day = "that day" if len(day_numbers) == 1 else "those days"
    return day_list, day_word, that_day


async def _trip_rule_day_numbers(
    trip: Trip, db: AsyncSession
) -> tuple[dict[str, list[int]], dict[int, str], dict[int, str], dict[int, str], float | None, set[int]]:
    """For each ACTIVE_RULES rule, which day numbers (1-indexed) trigger it —
    so generation can steer away from planning a mismatched activity for
    those days directly, instead of relying entirely on the auto-swap job to
    fix it afterward. Every rule runs against every day, in-horizon or not —
    each rule's own day_triggers() already handles a climatology day safely:
    RainRule substitutes rain_chance for heavy_rain_warning (see weather_rules
    .RainRule), while FogRule/ExtremeUVRule naturally never fire since
    visibility_km/uv_level are absent/"Unknown" on climatology days (Open-
    Meteo's Archive API has no historical visibility or UV data at all).
    WindRule/ExtremeHeatRule/ExtremeColdRule/BeachSafetyRule read fields
    (wind_level, temp_min/max, beach_safety_level) climatology genuinely
    computes as real historical averages, so they fire the same way on
    either source. The last return value (`climatology_days`) tells the
    caller which day numbers came from climatology, so it can phrase those
    differently — a historical average deserves softer wording than a live
    forecast, not the same sentence.

    Also returns a day_number -> human-readable rainy-hour-window mapping
    (e.g. "between 08:00 and 11:00"), populated only for heavy-rain (not
    thunderstorm) days where hourly data was available to identify a
    specific window. Days in this second dict get a targeted sentence
    telling Claude which hours to avoid instead of the blanket "plan only
    indoor activities" wording — letting it schedule around the rain
    directly when it first builds the itinerary, the same hourly data the
    swap job separately uses later to decide which already-scheduled
    activities are actually affected. Thunderstorm-triggered days, and
    heavy-rain days where hourly data wasn't available, are absent from
    this dict and keep the existing blanket wording via rule_day_numbers.

    Also returns day_number -> sunrise and day_number -> sunset mappings
    ("%I:%M %p" strings), read straight off the same forecast_days response
    used above — no extra fetch. `.get()`, not direct indexing: a day
    missing either field (e.g. a test fixture, or a climatology-fallback day
    with no sunrise/sunset) is simply absent from both dicts rather than
    raising.

    Also returns the trip's average expected temperature (mean of every
    known temp_max/temp_min across the *entire* trip range, not just the
    forecast horizon) — get_weather_prediction() already blends real forecast
    days with historical-climatology days for anything beyond the horizon
    (see weather_service.py), so a far-future trip planned entirely beyond
    real forecast range still gets a historically-informed "expect ~X°C"
    signal instead of no seasonal context at all.
    """
    if trip.lat == 0.0 and trip.lng == 0.0:
        coords = geocoding_service.geocode(trip.destination)
        if not coords:
            return {}, {}, {}, {}, None, set()
        trip.lat, trip.lng = coords
        await db.commit()

    today = date.today()
    horizon = today + timedelta(days=FORECAST_HORIZON_DAYS)
    window_start = max(today, trip.start_date)
    # Not capped to the forecast horizon — get_weather_prediction() already
    # falls back to climatology beyond it, and the average-temperature signal
    # below wants every day of the trip, not just the in-horizon portion.
    window_end = trip.end_date
    if window_start > window_end:
        return {}, {}, {}, {}, None, set()

    try:
        forecast_days = get_weather_prediction(
            trip.lat, trip.lng, window_start.isoformat(), window_end.isoformat()
        )
    except Exception:
        return {}, {}, {}, {}, None, set()  # a weather fetch failure shouldn't block itinerary generation

    # Hourly data has no climatology equivalent (Open-Meteo doesn't offer
    # historical hourly detail here) and is only used for rain-window
    # precision below, which only makes sense for a real near-term forecast
    # anyway — capped to the horizon regardless of how far window_end goes,
    # and skipped entirely once the whole requested range is beyond it.
    hourly_window_end = min(window_end, horizon)
    if window_start > hourly_window_end:
        hourly_days = []
    else:
        try:
            hourly_days = get_hourly_weather(
                trip.lat, trip.lng, window_start.isoformat(), hourly_window_end.isoformat()
            )
        except Exception:
            hourly_days = []  # no hourly data -> rain days fall back to the blanket sentence

    hourly_by_date: dict[str, list[dict]] = {}
    for entry in hourly_days:
        hourly_by_date.setdefault(entry["time"][:10], []).append(entry)

    rain_rule = RainRule()
    rule_day_numbers: dict[str, list[int]] = {rule.id: [] for rule in ACTIVE_RULES}
    rain_windows: dict[int, str] = {}
    sunrise_by_day: dict[int, str] = {}
    sunset_by_day: dict[int, str] = {}
    known_temps: list[float] = []
    climatology_days: set[int] = set()
    for forecast_day in forecast_days:
        day_number = (date.fromisoformat(forecast_day["date"]) - trip.start_date).days + 1

        sunrise = forecast_day.get("sunrise")
        sunset = forecast_day.get("sunset")
        if sunrise and sunset:
            sunrise_by_day[day_number] = sunrise
            sunset_by_day[day_number] = sunset

        if forecast_day.get("is_climatology"):
            climatology_days.add(day_number)

        for rule in ACTIVE_RULES:
            if rule.day_triggers(forecast_day):
                rule_day_numbers[rule.id].append(day_number)

        # Hourly rain-window refinement only ever applies to a real forecast
        # day — hourly data has no climatology equivalent, and climatology's
        # rain_chance-triggered days (see RainRule.day_triggers) get their
        # own historical-wording sentence in generate_itinerary() instead.
        if not forecast_day.get("is_climatology"):
            is_heavy_rain_day = (
                forecast_day.get("heavy_rain_warning")
                and forecast_day.get("weather_code") not in RainRule.THUNDERSTORM_CODES
            )
            if is_heavy_rain_day:
                hourly_day = hourly_by_date.get(forecast_day["date"])
                if hourly_day:
                    window = rain_rule.describe_rainy_window(hourly_day)
                    if window:
                        rain_windows[day_number] = window

        for temp in (forecast_day.get("temp_max"), forecast_day.get("temp_min")):
            if temp is not None:
                known_temps.append(temp)

    avg_temp = round(statistics.mean(known_temps), 1) if known_temps else None

    return (
        {rid: sorted(days) for rid, days in rule_day_numbers.items()},
        rain_windows,
        sunrise_by_day,
        sunset_by_day,
        avg_temp,
        climatology_days,
    )


async def get_itinerary(trip_id: int, db: AsyncSession, user_id: int) -> dict:
    await _get_owned_trip(db, trip_id, user_id)

    result = await db.execute(
        select(Activity)
        .where(Activity.trip_id == trip_id)
        .order_by(Activity.day_date, Activity.time_slot)
    )
    activities = result.scalars().all()
    if not activities:
        return {"status": "not_generated"}

    days: dict[str, list[dict]] = {}
    for a in activities:
        days.setdefault(a.day_date.isoformat(), []).append({
            "id": a.id,
            "original_categories": a.original_categories,
            "alternate_categories": a.alternate_categories,
            "day_date": a.day_date,
            "name": a.name,
            "type": a.type,
            "time_slot": a.time_slot,
            "location": a.location,
            "description": a.description,
            "lat": a.lat,
            "lng": a.lng,
            "is_swapped": a.is_swapped,
            "alternate_name": a.alternate_name,
            "alternate_location": a.alternate_location,
            "swap_reason": a.swap_reason,
            "swap_status": a.swap_status,
            "swap_attempts": a.swap_attempts or 0,
            "swap_attempts_max": swap_service.MAX_SWAP_ATTEMPTS,
            # Server-decided so the UI never hardcodes the cap: only a live,
            # pending suggestion with attempts left can ask for another.
            "can_suggest_another": (
                a.swap_status == "pending"
                and not a.is_fixed
                and a.day_date >= date.today()
                and (a.swap_attempts or 0) < swap_service.MAX_SWAP_ATTEMPTS
            ),
            "weather_sensitivity": a.weather_sensitivity,
            "is_fixed": a.is_fixed,
            "place_id": a.place_id,
            "validation_status": a.validation_status,
            "validation_note": a.validation_note,
        })

    return {"days": [{"date": d, "activities": acts} for d, acts in sorted(days.items())]}


async def generate_itinerary(trip_id: int, db: AsyncSession, user_id: int) -> dict:
    trip = await _get_owned_trip(db, trip_id, user_id)

    if not settings.anthropic_api_key:
        return {
            "status": "not_configured",
            "message": "AI itinerary generation requires ANTHROPIC_API_KEY in backend/.env.",
        }

    num_days = (trip.end_date - trip.start_date).days + 1
    client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)

    # Scale the output budget with trip length — a fixed 4096 truncates
    # Claude's JSON mid-generation for longer trips (~10+ days), regardless
    # of destination. Capped at 16000 to stay within the non-streaming
    # request's safe timeout window; very long trips may still truncate,
    # but that now fails cleanly (see the try/except below) instead of a
    # raw 500.
    max_tokens = min(max(4096, num_days * 700 + 1500), 16000)

    destination = trip.destination

    content = f'Plan a {num_days}-day {destination} itinerary for the trip "{trip.name}".'

    rule_day_numbers, rain_windows, sunrise_by_day, sunset_by_day, avg_temp, climatology_days = (
        await _trip_rule_day_numbers(trip, db)
    )
    for rule in ACTIVE_RULES:
        day_numbers = rule_day_numbers.get(rule.id, [])
        if not day_numbers:
            continue

        if rule.id == "rain":
            # Rain specifically (not just "any blanket rule" — rain_windows
            # only ever holds rain's hourly windows, so this must key off
            # the rule's actual identity, not the incidental fact that its
            # avoid_phrase happens to be None. Coupling this to
            # `avoid_phrase is None` instead would silently misattribute a
            # "rain expected roughly <window>" sentence to a future
            # non-rain blanket rule whose day numbers happened to collide
            # with rain's, since rain_windows knows nothing about any other
            # rule).
            #
            # Days with a known specific rainy-hour window (rain_windows)
            # get their own sentence so Claude can schedule around it
            # directly; real-forecast days without one (thunderstorm days,
            # or heavy-rain days where hourly data wasn't available) keep
            # the original whole-day wording, unchanged from before
            # targeted rules or hourly refinement existed; climatology-
            # triggered days (rain_chance, not a live warning) get their own
            # softer historical wording instead of either.
            windowed_days = [d for d in day_numbers if d in rain_windows]
            blanket_days = [d for d in day_numbers if d not in rain_windows and d not in climatology_days]
            historical_days = [d for d in day_numbers if d in climatology_days]

            for day_number in windowed_days:
                content += (
                    f' Day {day_number} has rain expected roughly {rain_windows[day_number]} — '
                    f'schedule outdoor activities outside that window where possible, or plan '
                    f'something indoor for it.'
                )

            if blanket_days:
                day_list, day_word, that_day = _day_phrase(blanket_days)
                content += (
                    f' Heavy rain is already forecast for {day_word} {day_list} of this trip — '
                    f'plan only indoor activities for {that_day}, not outdoor ones.'
                )

            if historical_days:
                day_list, day_word, that_day = _day_phrase(historical_days)
                content += (
                    f' {day_word.capitalize()} {day_list} of this trip (beyond the real forecast '
                    f'range) has historically been rainy around this time of year at this '
                    f'destination — consider planning only indoor activities for {that_day}, or '
                    f'keeping a flexible backup, if possible.'
                )
        else:
            real_days = [d for d in day_numbers if d not in climatology_days]
            historical_days = [d for d in day_numbers if d in climatology_days]

            if real_days:
                day_list, day_word, that_day = _day_phrase(real_days)
                content += (
                    f' {day_word.capitalize()} {day_list} may not be suitable for '
                    f'{rule.avoid_phrase} — avoid planning those for {that_day} if possible.'
                )

            if historical_days:
                day_list, day_word, that_day = _day_phrase(historical_days)
                content += (
                    f' {day_word.capitalize()} {day_list} of this trip (beyond the real forecast '
                    f'range) has historically not been ideal for {rule.avoid_phrase} around this '
                    f'time of year at this destination — consider avoiding planning those for '
                    f'{that_day} if possible.'
                )

    if sunset_by_day:
        sunrise_desc = _summarize_sun_times(list(sunrise_by_day.values()))
        sunset_desc = _summarize_sun_times(list(sunset_by_day.values()))
        content += (
            f' In {destination} during this trip, sunrise is {sunrise_desc} and sunset is '
            f'{sunset_desc}.'
        )

    if avg_temp is not None:
        content += (
            f" This trip's weather is expected to average around {avg_temp}°C — plan "
            f"activities appropriate for that temperature, while still including the "
            f"destination's iconic must-see landmarks regardless of weather."
        )

    if trip.arrival_time:
        content += (
            f' The traveler lands in {destination} at {trip.arrival_time} on day 1 — '
            f'day 1 activities should start after that time.'
        )
    if trip.departure_time:
        content += (
            f' The traveler departs {destination} at {trip.departure_time} on the last day — '
            f'the last day should end well before that time.'
        )
    if trip.hotel_address:
        content += (
            f' The traveler is staying at {trip.hotel_address} — each day\'s activities '
            f'should form a sensible route starting and ending near this location, not '
            f'requiring long detours back to it partway through the day.'
        )
    if trip.original_plan:
        content += (
            f' The traveler already has some ideas for this trip — work around them where '
            f'reasonable rather than ignoring them: "{trip.original_plan}"'
        )

    fixed_result = await db.execute(
        select(Activity).where(Activity.trip_id == trip_id, Activity.is_fixed.is_(True))
    )
    fixed_activities = fixed_result.scalars().all()
    if fixed_activities:
        fixed_lines = [
            f'Day {(a.day_date - trip.start_date).days + 1}, {a.time_slot}: '
            f'"{a.name}" at "{a.location}" (already booked, fixed)'
            for a in fixed_activities
        ]
        content += (
            f' The traveler already has these fixed commitments booked — do not schedule '
            f'anything else during these same days/time slots, and build the rest of each '
            f"affected day's plan around them: " + "; ".join(fixed_lines) + "."
        )

    preferences = await resolve_trip_preferences(db, trip)
    guidance = build_preference_prompt(preferences.effective_preferences)
    if guidance:
        content += " " + guidance

    # Real places from Google for Claude to choose from. Empty (no key, Google down, too few
    # results) means generation works exactly as it always has.
    candidates = await itinerary_places.fetch_candidates(destination, trip.lat, trip.lng, num_days)
    # A place the traveller has already booked (fixed) is theirs and stays where it is, so it
    # isn't offered again: otherwise Claude could schedule it a second time on another day.
    candidates = [
        p for p in candidates
        if not any(
            (a.place_id and a.place_id == p.place_id)
            or itinerary_places.same_place(a.name, p.name, destination)
            for a in fixed_activities
        )
    ]
    by_id = {p.place_id: p for p in candidates}
    candidates_text = itinerary_places.format_candidates(candidates) if candidates else ""
    schema = itinerary_places.with_place_id(ITINERARY_SCHEMA) if candidates else ITINERARY_SCHEMA
    if candidates:
        content += itinerary_places.prompt_block(candidates)

    system_prompt = (
                f"You plan {destination} travel itineraries. Prioritize the most iconic, "
                f"must-see landmarks in {destination} that a first-time tourist would want "
                f"to visit — do not skip famous landmarks in favor of only lesser-known "
                f"spots. Suggest a realistic mix of indoor and outdoor activities, 3-4 "
                f"activities per day, with specific time slots (e.g. '09:00 - 11:00') and "
                f"real {destination} locations. "
                f"When the prompt below states this trip's sunrise and sunset times, treat "
                f"that as the full daylight window for outdoor activities and use it — don't "
                f"cluster them all in the morning and finish hours before sunset out of habit, "
                f"whether sunset is early (winter, e.g. 4pm) or late (summer, e.g. 9pm); spread "
                f"them across the daylight available instead. This isn't only about outdoor "
                f"activities, though: round out "
                f"every day with an evening plan (dinner, a show, an evening walk or market) "
                f"instead of finishing by mid-afternoon just because the day's earlier "
                f"activities — indoor or outdoor — already wrapped up, including on "
                f"indoor-heavy or rainy days. Keep a realistic evening cutoff around 8-9pm "
                f"regardless of how late sunset actually falls (e.g. summer in northern "
                f"Europe, where it may not set until 9:30-10:30pm) — a day's activities "
                f"shouldn't run later than that. "
                f"Each day's activities must be grouped by "
                f"geographic area and ordered into a sensible one-directional route — never "
                f"schedule a day that crosses the city, comes back, then crosses it again. "
                f"For every activity, also give its real approximate latitude and longitude "
                f"as decimal degrees, using your own knowledge of that specific activity's "
                f"actual location in {destination} — not a placeholder, not the city's "
                f"center point, and not any location mentioned elsewhere in these "
                f"instructions. "
                f"When weather conditions vary across the trip's days, prefer scheduling "
                f"weather-sensitive activities (beach, viewpoints, hikes) on the best-suited "
                f"days rather than a fixed order — rearrange which activities fall on which "
                f"day if that produces a better overall fit. "
                f"For every activity, also tag weather_sensitivity as a list — empty if none "
                f"apply. {WEATHER_SENSITIVITY_GUIDANCE}"
    )
    if candidates:
        system_prompt += itinerary_places.system_suffix(bool(trip.original_plan))

    try:
        response = await client.messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": content}],
            output_config={"format": {"type": "json_schema", "schema": schema}},
        )
    except anthropic.AuthenticationError:
        return {"status": "error", "message": "ANTHROPIC_API_KEY was rejected — check the key in backend/.env."}
    except anthropic.RateLimitError:
        return {"status": "error", "message": "Rate limited by Anthropic — try again shortly."}
    except anthropic.APIStatusError as e:
        return {"status": "error", "message": f"Anthropic API error: {e.message}"}
    except anthropic.APIConnectionError:
        return {"status": "error", "message": "Could not reach the Anthropic API."}

    text = next(block.text for block in response.content if block.type == "text")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {
            "status": "error",
            "message": (
                "The itinerary response was cut off before it could be parsed — "
                "this usually happens on longer trips. Try a shorter date range, "
                "or generate it again."
            ),
        }

    own_idea_slots: set[tuple[int, int]] = set()
    if candidates:
        # The traveller's own ideas are never replaced: look them up so they get a real
        # address and hours, and leave them out of the redo. That covers the ones Claude
        # couldn't list and the ones it picked from the list.
        if trip.original_plan:
            own_idea_slots = itinerary_places.own_idea_positions(
                data, num_days, by_id, trip.original_plan, destination,
            )
            await itinerary_places.resolve_unlisted(
                data, num_days, destination, trip.lat, trip.lng, by_id, own_idea_slots,
            )
        await itinerary_places.regenerate_failed(
            client, model=MODEL, system_prompt=system_prompt, itinerary_schema=ITINERARY_SCHEMA,
            data=data, start=trip.start_date, num_days=num_days, by_id=by_id,
            candidates_text=candidates_text, skip=own_idea_slots, own_ideas=trip.original_plan or "",
        )

    # Fixed activities (already fetched above, and told to Claude in the
    # prompt) are never deleted or re-inserted — they survive a regenerate
    # untouched, which is the entire point of marking something fixed.
    await swap_history.discard_open_for_trip(db, trip_id, only_unfixed=True)
    await db.execute(
        delete(Activity).where(Activity.trip_id == trip_id, Activity.is_fixed.is_(False))
    )
    for offset, day in enumerate(data["days"][:num_days]):
        day_date = trip.start_date + timedelta(days=offset)
        for index, activity in enumerate(day["activities"]):
            if candidates:
                itinerary_places.finalize(activity, day_date, by_id, own_idea=(offset, index) in own_idea_slots)
            weather_sensitivity = activity.pop("weather_sensitivity", [])
            db.add(Activity(
                trip_id=trip_id, day_date=day_date,
                weather_sensitivity=",".join(weather_sensitivity),
                original_categories=activity_categories(activity.pop("categories", None)),
                **activity,
            ))
    await db.commit()

    return await get_itinerary(trip_id, db, user_id)


async def update_activity(
    trip_id: int, activity_id: int, patch: UpdateActivityRequest, db: AsyncSession, user_id: int,
) -> dict:
    """Direct edit of a single activity's day/time/name/location/fixed-state.

    Unlike generate_itinerary(), this never touches any other activity —
    it's a narrow, explicit edit with no auto-regenerate side effect (same
    philosophy as trips_service.update_trip_details: the user decides
    separately whether anything else needs revisiting afterward).
    """
    trip = await _get_owned_trip(db, trip_id, user_id)
    activity = await _get_owned_activity(db, trip_id, activity_id)

    data = patch.model_dump(exclude_unset=True)

    # location without matching coordinates would silently reintroduce the
    # address/map-pin drift bug this endpoint's contract is built to avoid —
    # the frontend's location search always produces both together, so
    # their absence here means a caller bypassing that contract.
    if "location" in data and ("lat" not in data or "lng" not in data):
        raise HTTPException(
            status_code=400,
            detail="lat and lng must be provided together with location.",
        )

    if "day_date" in data and data["day_date"] is not None:
        if not (trip.start_date <= data["day_date"] <= trip.end_date):
            raise HTTPException(
                status_code=400,
                detail="day_date must fall within the trip's date range.",
            )

    # Editing name/location replaces "the current plan" — a stale swap
    # record layered on top of a freshly-edited activity would show a
    # strikethrough/alternate for something the user just deliberately set.
    # Compared against what's currently *displayed* (the alternate, if
    # swapped) rather than just checking whether the key is present — the
    # edit-activity form always submits name/location pre-filled with the
    # current value, even when the user only changed something else (day,
    # time, is_fixed), so presence alone would wipe a real swap on every
    # unrelated edit.
    current_name = activity.alternate_name if activity.is_swapped else activity.name
    current_location = activity.alternate_location if activity.is_swapped else activity.location
    identity_changed = (
        ("name" in data and data["name"] != current_name)
        or ("location" in data and data["location"] != current_location)
    )
    if identity_changed:
        activity.original_categories = None
        activity.alternate_categories = None
    # Resubmitted unchanged on a swapped activity, name/location hold the
    # *alternate* — writing them back would overwrite the original plan with
    # the replacement (and break revert). Not a rename, so don't touch them.
    if activity.is_swapped and not identity_changed:
        data.pop("name", None)
        data.pop("location", None)
    # Also drops a pending/rejected/accepted swap outcome: the user replaced
    # the plan themselves, so a stale suggestion (or a "declined" record that
    # would block a fresh one) no longer describes this activity.
    if identity_changed and (activity.is_swapped or activity.swap_status != ""):
        activity.is_swapped = False
        activity.swapped_at = None
        activity.original_lat = None
        activity.original_lng = None
        await swap_service.withdraw_suggestion(db, activity, "discarded")
    # Marking it fixed (already booked) means a weather swap no longer applies.
    elif data.get("is_fixed") is True and activity.swap_status == "pending":
        await swap_service.withdraw_suggestion(db, activity, "discarded")
    # Moved to another day: a pending suggestion was for the old day's weather,
    # and a "declined" would otherwise block any suggestion for the new day's.
    # Moved to another time: a pending suggestion's venue was only checked as open for the
    # old slot, so it can't be accepted blindly. (A "declined" stays: the weather is the same.)
    # An accepted swap is the user's choice and moves with the activity.
    elif (
        ("day_date" in data and data["day_date"] != activity.day_date
         and activity.swap_status in ("pending", "rejected"))
        or ("time_slot" in data and data["time_slot"] != activity.time_slot
            and activity.swap_status == "pending")
    ):
        await swap_service.withdraw_suggestion(db, activity, "discarded")

    # Whether it is open depends on which place, which day and which time, so any of those
    # changing makes the old result stale. The user's own choices are never altered: this
    # only records a fresh result (or clears the old one when nothing can be confirmed).
    # A swapped activity shows the alternate, so it is the alternate that gets rechecked.
    recheck = (
        identity_changed
        or ("day_date" in data and data["day_date"] != activity.day_date)
        or ("time_slot" in data and data["time_slot"] != activity.time_slot)
    )

    for field, value in data.items():
        setattr(activity, field, value)

    if recheck:
        checked = await place_check.check_activity(
            activity.alternate_name if activity.is_swapped else activity.name,
            trip.destination, activity.lat, activity.lng, activity.day_date, activity.time_slot,
        )
        if not identity_changed and not checked["place_id"]:
            # Only the day or time changed, so it is the same place. Google being down (or not
            # matching this time) shouldn't make us forget which place it is.
            checked["place_id"] = activity.place_id
        for field, value in checked.items():
            setattr(activity, field, value)

    await db.commit()
    return await get_itinerary(trip_id, db, user_id)


async def _tag_weather_sensitivity(name: str, location: str, activity_type: str, destination: str) -> list[str]:
    """Classify a single user-added activity's weather-sensitivity tags via
    Claude, mirroring the tagging generate_itinerary() already does for
    Claude-authored activities — so an activity a user adds manually is
    still correctly considered by auto_swap_service's targeted rules (e.g.
    a manually-added viewpoint still counts as view_dependent for FogRule).

    Best-effort: a tagging failure shouldn't block adding the activity, it
    just leaves it untagged (same as any activity with no matching tag
    today — it still gets the blanket rules, just not the targeted ones).
    """
    if not settings.anthropic_api_key:
        return []
    try:
        client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, timeout=30.0)
        response = await client.messages.create(
            model=MODEL,
            max_tokens=128,
            system=(
                "You tag travel activities for weather sensitivity. Given an "
                "activity's name, location, and indoor/outdoor type, decide which of "
                "view_dependent, wind_exposed, strenuous_outdoor, and beach apply — "
                f"empty list if none. {WEATHER_SENSITIVITY_GUIDANCE}"
            ),
            messages=[{
                "role": "user",
                "content": f'Activity: "{name}" at "{location}" in {destination}. Type: {activity_type}.',
            }],
            output_config={"format": {"type": "json_schema", "schema": TAG_SCHEMA}},
        )
        text = next(block.text for block in response.content if block.type == "text")
        return json.loads(text)["weather_sensitivity"]
    except Exception:
        return []


async def create_activity(
    trip_id: int, body: CreateActivityRequest, db: AsyncSession, user_id: int,
) -> dict:
    """Direct manual add of a single activity — the counterpart to
    update_activity(): a narrow, explicit insert with no auto-regenerate
    side effect. Unlike Claude-generated activities, a user-added one has no
    weather_sensitivity tag from the generation prompt, so it's classified
    here via its own small Claude call before insert (see
    _tag_weather_sensitivity) — otherwise it would silently never qualify
    for the targeted weather rules (fog/wind/heat/cold/beach), only the
    blanket ones.
    """
    trip = await _get_owned_trip(db, trip_id, user_id)

    if not (trip.start_date <= body.day_date <= trip.end_date):
        raise HTTPException(
            status_code=400,
            detail="day_date must fall within the trip's date range.",
        )

    weather_sensitivity = await _tag_weather_sensitivity(
        body.name, body.location, body.type, trip.destination
    )

    checked = await place_check.check_activity(
        body.name, trip.destination, body.lat, body.lng, body.day_date, body.time_slot,
    )

    db.add(Activity(
        trip_id=trip_id,
        day_date=body.day_date,
        time_slot=body.time_slot,
        name=body.name,
        type=body.type,
        location=body.location,
        lat=body.lat,
        lng=body.lng,
        is_fixed=body.is_fixed,
        weather_sensitivity=",".join(weather_sensitivity),
        **checked,
    ))
    await db.commit()
    return await get_itinerary(trip_id, db, user_id)


async def delete_activity(trip_id: int, activity_id: int, db: AsyncSession, user_id: int) -> dict:
    await _get_owned_trip(db, trip_id, user_id)
    activity = await _get_owned_activity(db, trip_id, activity_id)
    await swap_history.resolve_open(db, activity.id, "discarded")
    await db.delete(activity)
    await db.commit()
    return await get_itinerary(trip_id, db, user_id)


async def _resolve_swap(
    trip_id: int, activity_id: int, action: str, db: AsyncSession, user_id: int
) -> dict:
    """Shared body of accept/reject. Repeating the action that already
    happened is a no-op (a double-click or a retry must not error); anything
    else that isn't a live pending suggestion is a 409."""
    await _get_owned_trip(db, trip_id, user_id)
    activity = await _get_owned_activity(db, trip_id, activity_id, lock=True)

    outcome = "accepted" if action == "accept" else "rejected"
    if activity.swap_status == outcome:
        return await get_itinerary(trip_id, db, user_id)
    if activity.swap_status != "pending":
        detail = (
            f"This suggestion was already {activity.swap_status}."
            if activity.swap_status
            else "There is no suggested change for this activity."
        )
        raise HTTPException(status_code=409, detail=detail)
    _require_actionable(activity)

    if action == "accept":
        await swap_service.accept_swap(db, activity)
    else:
        await swap_service.reject_swap(db, activity)
    return await get_itinerary(trip_id, db, user_id)


def _require_actionable(activity: Activity) -> None:
    """A fixed activity can't be swapped, and a day that has passed is moot."""
    if activity.is_fixed:
        raise HTTPException(status_code=409, detail="This activity is fixed, so it can't be swapped.")
    if activity.day_date < date.today():
        raise HTTPException(status_code=409, detail="This activity's day has already passed.")


async def reopen_swap_for_user(trip_id: int, activity_id: int, db: AsyncSession, user_id: int) -> dict:
    """"Suggest again" on a rejected suggestion: back to pending with the same
    alternative (no Claude call). Already pending is a no-op."""
    trip = await _get_owned_trip(db, trip_id, user_id)
    activity = await _get_owned_activity(db, trip_id, activity_id, lock=True)

    if activity.swap_status == "pending":
        return await get_itinerary(trip_id, db, user_id)
    if activity.swap_status != "rejected":
        detail = (
            f"This suggestion was {activity.swap_status}, not declined."
            if activity.swap_status
            else "There is no declined suggestion for this activity."
        )
        raise HTTPException(status_code=409, detail=detail)
    _require_actionable(activity)

    # The suggestion was chosen for the time the activity had then. If it has been moved since,
    # make sure the venue is still open for the new slot before it can be accepted blindly.
    if activity.alternate_name:
        checked = await place_check.check_activity(
            activity.alternate_name, trip.destination, activity.alternate_lat or activity.lat,
            activity.alternate_lng or activity.lng, activity.day_date, activity.time_slot,
        )
        if checked["validation_status"] in (*activity_validation.FAILING_STATUSES, "partly_open"):
            await swap_service.withdraw_suggestion(db, activity, "discarded")
            await db.commit()
            raise HTTPException(
                status_code=409,
                detail="That place isn't open at this time, so the suggestion was removed. "
                       "A new one will come with the next weather check.",
            )

    await swap_service.reopen_swap(db, activity)
    return await get_itinerary(trip_id, db, user_id)


async def suggest_another_for_user(trip_id: int, activity_id: int, db: AsyncSession, user_id: int) -> dict:
    """"Suggest another": the user doesn't like the pending alternative, so ask
    Claude for a different one (never a venue already offered for this
    activity or already planned on the trip). Capped at MAX_SWAP_ATTEMPTS
    suggestions per activity. On any failure the existing suggestion stays and
    no attempt is counted."""
    trip = await _get_owned_trip(db, trip_id, user_id)
    activity = await _get_owned_activity(db, trip_id, activity_id)

    if activity.swap_status != "pending":
        detail = (
            f"This suggestion was already {activity.swap_status}."
            if activity.swap_status
            else "There is no suggested change for this activity."
        )
        raise HTTPException(status_code=409, detail=detail)
    _require_actionable(activity)
    attempts_before = activity.swap_attempts or 0
    if attempts_before >= swap_service.MAX_SWAP_ATTEMPTS:
        raise HTTPException(
            status_code=409,
            detail="You've seen the maximum number of suggestions for this activity.",
        )

    declined = await swap_history.offered_names(db, activity.id)
    exclude = set(declined)
    for other in (await db.execute(select(Activity).where(Activity.trip_id == trip_id))).scalars():
        exclude.add(other.alternate_name if other.is_swapped else other.name)
        # Another activity's still-pending suggestion isn't planned yet, but
        # offering the same venue twice would collide once both are accepted
        # (the weather check's planned_names does the same).
        if other.swap_status == "pending":
            exclude.add(other.alternate_name)
    exclude.discard("")

    preferences = await resolve_trip_preferences(db, trip)
    try:
        alternate = await swap_service.find_alternative_activity(
            activity, trip, activity.swap_reason,
            exclude_names=sorted(exclude), declined_names=declined,
            preferences=preferences.effective_preferences,
        )
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="Couldn't find another suggestion right now — please try again.",
        )
    # Claude is told not to repeat a venue, but a model can still ignore that —
    # showing the user the same place again as "another" would be worse than
    # failing, and a failure costs no attempt.
    if alternate["name"].strip().lower() in {n.strip().lower() for n in exclude}:
        raise HTTPException(
            status_code=502,
            detail="Couldn't find another suggestion right now — please try again.",
        )

    # Claude took a while: re-read the row under a lock and make sure the user
    # (another tab, a regenerate) or the weather check didn't change it.
    activity = await _get_owned_activity(db, trip_id, activity_id, lock=True)
    if activity.swap_status != "pending" or (activity.swap_attempts or 0) != attempts_before:
        raise HTTPException(
            status_code=409,
            detail="This suggestion changed while we were looking — refresh and try again.",
        )

    previous = await swap_history.latest_row(db, activity.id)
    await swap_history.resolve_open(db, activity.id, "replaced")
    await swap_service.suggest_swap(
        db, activity, alternate, activity.swap_reason, activity.swap_score_trace,
        trip=trip, source="user", rule_id=previous.rule_id if previous else "",
    )
    return await get_itinerary(trip_id, db, user_id)


async def accept_swap_for_user(trip_id: int, activity_id: int, db: AsyncSession, user_id: int) -> dict:
    return await _resolve_swap(trip_id, activity_id, "accept", db, user_id)


async def reject_swap_for_user(trip_id: int, activity_id: int, db: AsyncSession, user_id: int) -> dict:
    return await _resolve_swap(trip_id, activity_id, "reject", db, user_id)


async def _get_owned_trip(db: AsyncSession, trip_id: int, user_id: int) -> Trip:
    result = await db.execute(select(Trip).where(Trip.id == trip_id, Trip.user_id == user_id))
    trip = result.scalar_one_or_none()
    if trip is None:
        raise HTTPException(status_code=404, detail="Trip not found")
    return trip


async def _get_owned_activity(
    db: AsyncSession, trip_id: int, activity_id: int, lock: bool = False
) -> Activity:
    query = select(Activity).where(Activity.id == activity_id, Activity.trip_id == trip_id)
    if lock:
        # SELECT ... FOR UPDATE — keeps a user's accept/reject click and the
        # scheduled weather check from interleaving on the same row.
        # populate_existing: re-read the row even if this session already
        # loaded it (suggest_another_for_user reads it, then calls Claude,
        # then re-locks it to check nothing changed in between).
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    activity = result.scalar_one_or_none()
    if activity is None:
        raise HTTPException(status_code=404, detail="Activity not found")
    return activity
