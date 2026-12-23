import json
from datetime import datetime

import anthropic
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.activity import Activity
from models.trip import Trip
from schemas.personalisation import Preferences
from services.personalisation_constants import CATEGORY_SCHEMA, activity_categories
from services.personalisation_prompt import build_preference_prompt

MODEL = "claude-haiku-4-5"

ALTERNATE_ACTIVITY_SCHEMA = {
    "type": "object",
    "properties": {
        "categories": CATEGORY_SCHEMA,
        "name": {"type": "string"},
        "location": {"type": "string"},
        "lat": {"type": "number"},
        "lng": {"type": "number"},
        # Matches ITINERARY_SCHEMA's per-activity "type" field/enum in
        # itinerary_service.py — whichever this alternative actually is
        # (Claude may pick indoor or a different outdoor spot, see the
        # system prompt below), not assumed to always be indoor.
        "type": {"type": "string", "enum": ["indoor", "outdoor"]},
    },
    "required": ["name", "location", "lat", "lng", "type", "categories"],
    "additionalProperties": False,
}


async def find_alternative_activity(
    activity: Activity, trip: Trip, reason: str, exclude_names: list[str] = (),
    *, preferences: Preferences | None = None,
) -> dict:
    """Ask Claude for one real alternative to replace a weather-affected activity.

    `reason` is the WeatherRiskRule's trigger message (e.g. "Heavy rain expected
    (80% chance)", "Reduced visibility expected (900m) — the view would be
    ruined"). Rather than always assuming "go indoor" — right for rain, wrong
    for e.g. a foggy viewpoint where a different outdoor spot with no view
    dependency could fit just as well — the reason is passed straight through
    so Claude can judge whether the actual problem is the outdoor setting
    itself (go indoor) or something specific to the original activity (pick a
    different outdoor activity that doesn't have the same vulnerability).

    `exclude_names` should list every other activity already planned elsewhere in
    the trip (including past alternate names from earlier swaps) so Claude doesn't
    suggest something the traveler is already doing on a different day.

    Shares the model/schema/structured-output pattern used by
    itinerary_service.generate_itinerary, just scoped to a single activity.
    Raises on API/config failure — callers running this in a batch job should
    catch per-activity so one failure doesn't abort the whole run.
    """
    if not settings.anthropic_api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not configured")

    content = (
        f'The activity "{activity.name}" at "{activity.location}" '
        f'(time slot {activity.time_slot}) is affected by this: {reason}. Suggest one '
        f'real alternative nearby in {trip.destination} that avoids this specific '
        f'problem.'
    )
    other_activities = [n for n in exclude_names if n and n != activity.name]
    if other_activities:
        content += (
            f' The rest of this trip already includes: {", ".join(other_activities)}. '
            f'Do not suggest any of those — pick something different.'
        )

    if preferences is not None:
        guidance = build_preference_prompt(preferences)
        if guidance:
            content += " " + guidance

    client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, timeout=30.0)
    response = await client.messages.create(
        model=MODEL,
        max_tokens=512,
        system=(
            f"You suggest activity alternatives for {trip.destination} travel "
            f"itineraries when a planned activity is affected by weather. Suggest one "
            f"real, well-known venue reasonably close to the original activity's "
            f"location, suitable for the same time slot, that isn't already planned "
            f"elsewhere on the trip. Choose indoor if the problem is weather generally "
            f"(like rain or a thunderstorm) — going inside fixes that regardless of "
            f"activity. Choose a different outdoor spot instead if the problem is "
            f"specific to what the original activity needed (e.g. a view fog would "
            f"ruin, or open-water/height wind would make unsafe) rather than the "
            f"outdoor setting itself — outdoor is fine as long as the new activity "
            f"doesn't have the same specific vulnerability. The venue must be a real "
            f"place actually located in {trip.destination}, never a landmark from a "
            f"different city. Also give its real approximate latitude and longitude "
            f"as decimal degrees, using your own knowledge of that venue's actual "
            f"location — not a placeholder, not the original activity's coordinates, "
            f"and not any location mentioned elsewhere in these instructions. Also "
            f"state whether the venue you suggested is indoor or outdoor, matching "
            f"whichever you actually picked above — not always indoor."
        ),
        messages=[{"role": "user", "content": content}],
        output_config={"format": {"type": "json_schema", "schema": ALTERNATE_ACTIVITY_SCHEMA}},
    )
    text = next(block.text for block in response.content if block.type == "text")
    return json.loads(text)


async def apply_swap(
    db: AsyncSession,
    activity: Activity,
    alternate: dict,
    reason: str,
    score_trace: dict | None = None,
) -> None:
    activity.alternate_categories = activity_categories(alternate.get("categories"))
    activity.is_swapped = True
    activity.alternate_name = alternate["name"]
    activity.alternate_location = alternate["location"]
    activity.swap_reason = reason
    # The per-metric scores (see weather_rules.score_activity()) that
    # actually triggered this swap — None for a rain-caused swap, since
    # rain isn't part of the new scoring engine (see auto_swap_service.py).
    # Kept for auditability and so a future revert feature can recheck
    # exactly these metrics rather than re-deriving "why" from swap_reason's
    # free-text sentence.
    activity.swap_score_trace = score_trace
    activity.swapped_at = datetime.utcnow()
    activity.is_reverted = False
    # Stashed before being overwritten below — original_lat/lng have no
    # other backup (unlike name/location, which this function never
    # touches), so a later revert_activity() call needs these to restore
    # the map pin.
    activity.original_lat = activity.lat
    activity.original_lng = activity.lng
    # The map pin (lat/lng) has no separate pre/post-swap field — it always
    # reflects the activity's current plan, so it must move to the
    # alternative's coordinates here or it silently keeps pointing at the
    # rained-out original instead of the new venue.
    activity.lat = alternate["lat"]
    activity.lng = alternate["lng"]
    # Same reasoning as lat/lng above: `type` reflects the current plan, not
    # the pre-swap original. Claude can pick indoor OR a different outdoor
    # spot (see the system prompt above) — it must not be assumed indoor.
    activity.type = alternate["type"]
    await db.commit()


async def revert_activity(
    db: AsyncSession,
    activity: Activity,
    reason: str = "",
    score_trace: dict | None = None,
) -> None:
    """Undo a previous auto-swap once the weather that caused it has
    cleared (see auto_swap_service._check_revert). name/location were never
    touched by apply_swap, so they're already the original plan — only
    lat/lng/type (overwritten in place above with no other backup) need
    restoring here. `reason`/`score_trace` come from
    weather_rules.should_revert()'s dominant_metric/score_trace, kept for
    the same auditability reason apply_swap() keeps swap_reason/
    swap_score_trace."""
    activity.alternate_categories = None
    activity.is_swapped = False
    activity.alternate_name = ""
    activity.alternate_location = ""
    activity.swap_reason = ""
    activity.swap_score_trace = None
    activity.reverted_at = datetime.utcnow()
    activity.is_reverted = True
    activity.revert_reason = reason
    activity.revert_score = score_trace
    if activity.original_lat is not None:
        activity.lat = activity.original_lat
    if activity.original_lng is not None:
        activity.lng = activity.original_lng
    activity.original_lat = None
    activity.original_lng = None
    # Only outdoor activities are ever swap-eligible (see
    # auto_swap_service.run_auto_swap's Activity.type == "outdoor" filter),
    # so the pre-swap type is always known without needing its own backup.
    activity.type = "outdoor"
    await db.commit()
