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

from services import place_check, swap_history, swap_places

MODEL = "claude-haiku-4-5"

# Claude suggestions per activity per cycle: the weather check's own plus the
# user's "Suggest another" requests.
MAX_SWAP_ATTEMPTS = 3

# Times Claude may be asked when its pick isn't one of the listed real places.
MAX_PICK_ATTEMPTS = 2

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


# Extra system-prompt text for "Suggest another", appended AFTER the base prompt
# below — it only adds "not these", it doesn't replace or loosen anything. The
# venue must still be reasonably close to the original activity, fit the same
# time slot, be real and be in the destination, with indoor/outdoor chosen for
# the weather exactly as before. Asking for a different *kind* of place (not
# just a different name) is what stops a retry being a near-duplicate of the
# first answer, e.g. a second gallery on the same street.
DECLINED_GUIDANCE = (
    " The traveler has already been shown the venues listed as declined in the "
    "request and did not want them. Every requirement above still applies "
    "unchanged — the venue must still be a real place reasonably close to the "
    "original activity's location, suitable for the same time slot, and in the "
    "same city. It just must not be any declined venue, and should be a "
    "different kind of place or experience from them rather than a near-"
    "duplicate (for example, if a declined option was a gallery, offer a "
    "different type of attraction nearby). Keep the type field honest: it "
    "describes the venue itself (museums, galleries, theatres and cafés are "
    "indoor; parks, viewpoints and walks are outdoor), and the earlier rule "
    "about choosing indoor for general weather problems still holds."
)


async def find_alternative_activity(
    activity: Activity, trip: Trip, reason: str, exclude_names: list[str] = (),
    declined_names: list[str] = (),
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

    `declined_names` is set only for "Suggest another": the venues this traveler
    has already been offered for this activity. They are named in the request as
    declined and DECLINED_GUIDANCE is appended to the system prompt. Leave it
    empty for the weather check's own first suggestion, whose prompt is unchanged.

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

    declined = [n for n in declined_names if n and n != activity.name]
    if declined:
        content += (
            f' The traveler was already offered and declined: {", ".join(declined)}. '
            f'Suggest a different venue that still meets every requirement above.'
        )

    # Real places open at this slot, when Google can supply them; otherwise Claude suggests
    # a venue from its own knowledge exactly as before.
    candidates = await swap_places.fetch_swap_candidates(
        activity, trip, exclude_names=exclude_names, declined_names=declined_names,
    )
    by_id = {p.place_id: p for p in candidates}
    schema = swap_places.with_place_id(ALTERNATE_ACTIVITY_SCHEMA) if candidates else ALTERNATE_ACTIVITY_SCHEMA
    if candidates:
        content += swap_places.prompt_block(candidates)

    client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, timeout=30.0)
    system_prompt = (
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
            + (DECLINED_GUIDANCE if declined else "")
    )
    if candidates:
        system_prompt += swap_places.SYSTEM_SUFFIX

    # A pick that isn't one of the listed places gets one more try, then the whole
    # request fails (callers already handle that: no suggestion, no attempt counted).
    for attempt in range(MAX_PICK_ATTEMPTS if candidates else 1):
        response = await client.messages.create(
            model=MODEL,
            max_tokens=512,
            system=system_prompt,
            messages=[{"role": "user", "content": content}],
            output_config={"format": {"type": "json_schema", "schema": schema}},
        )
        text = next(block.text for block in response.content if block.type == "text")
        alternate = json.loads(text)
        if not candidates:
            return alternate
        enriched = swap_places.enrich(alternate, by_id)
        if enriched is not None:
            return enriched
    raise ValueError("the suggested place was not one of the listed places")


async def suggest_swap(
    db: AsyncSession,
    activity: Activity,
    alternate: dict,
    reason: str,
    score_trace: dict | None = None,
    *,
    trip: Trip | None = None,
    source: str = "auto",
    rule_id: str = "",
) -> None:
    """Record Claude's alternative as a *pending* suggestion — the itinerary
    itself (is_swapped, lat/lng/type) is untouched until the user accepts
    via accept_swap(). The alternate's pin/type are held in alternate_lat/
    lng/type so accept_swap() can apply them without another Claude call.

    With `trip`, the attempt is also written to the swap_suggestions history
    (same transaction); `source` is "auto" for the weather check's own
    suggestion, "user" for a "Suggest another"."""
    activity.swap_attempts = (activity.swap_attempts or 0) + 1
    activity.swap_status = "pending"
    activity.swap_resolved_at = None
    activity.alternate_categories = activity_categories(alternate.get("categories"))
    activity.alternate_name = alternate["name"]
    activity.alternate_location = alternate["location"]
    activity.alternate_lat = alternate["lat"]
    activity.alternate_lng = alternate["lng"]
    activity.alternate_type = alternate["type"]
    activity.alternate_place_id = alternate.get("place_id", "")
    activity.swap_reason = reason
    # The per-metric scores (see weather_rules.score_activity()) that
    # actually triggered this suggestion — None for a rain-caused one, since
    # rain isn't part of the new scoring engine (see auto_swap_service.py).
    # Kept for auditability and so a later revert can recheck exactly these
    # metrics rather than re-deriving "why" from swap_reason's free-text.
    activity.swap_score_trace = score_trace
    if trip is not None:
        swap_history.record_suggestion(
            db, activity, trip, alternate, reason,
            attempt=activity.swap_attempts, source=source, rule_id=rule_id,
            score=(score_trace or {}).get("adjusted"), model=MODEL,
        )
    await db.commit()


async def accept_swap(db: AsyncSession, activity: Activity) -> None:
    """Apply a pending suggestion to the itinerary — the user said yes."""
    now = datetime.utcnow()
    await swap_history.resolve_open(db, activity.id, "accepted")
    activity.is_swapped = True
    activity.swap_status = "accepted"
    activity.swap_resolved_at = now
    activity.swapped_at = now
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
    if activity.alternate_lat is not None:
        activity.lat = activity.alternate_lat
    if activity.alternate_lng is not None:
        activity.lng = activity.alternate_lng
    # Same reasoning as lat/lng above: `type` reflects the current plan, not
    # the pre-swap original. Claude can pick indoor OR a different outdoor
    # spot (see the system prompt above) — it must not be assumed indoor.
    if activity.alternate_type:
        activity.type = activity.alternate_type
    # The place fields described the original; the card now shows the alternate, which was
    # already open at this slot when it was suggested. A later move rechecks it.
    activity.place_id = activity.alternate_place_id
    activity.validation_status = ""
    activity.validation_note = ""
    activity.validated_at = None
    await db.commit()


async def reject_swap(db: AsyncSession, activity: Activity) -> None:
    """The user kept the original plan. The alternate venue stays on the
    row as a record of what was declined; auto_swap_service never
    re-suggests a rejected activity."""
    await swap_history.resolve_open(db, activity.id, "rejected")
    activity.swap_status = "rejected"
    activity.swap_resolved_at = datetime.utcnow()
    await db.commit()


async def reopen_swap(db: AsyncSession, activity: Activity) -> None:
    """"Suggest again": a rejected suggestion goes back to pending, same
    alternative, no new Claude call. If the weather has cleared since, the
    next scheduled check withdraws it like any stale pending suggestion."""
    await swap_history.reopen_latest_rejected(db, activity.id)
    activity.swap_status = "pending"
    activity.swap_resolved_at = None
    await db.commit()


def clear_suggestion(activity: Activity) -> None:
    """Drop a suggestion's fields without committing (callers own the commit):
    the weather cleared, or the user edited the activity themselves. Callers
    close the history row first — see withdraw_suggestion()."""
    activity.alternate_categories = None
    activity.swap_status = ""
    activity.swap_resolved_at = None
    activity.swap_attempts = 0
    activity.alternate_name = ""
    activity.alternate_location = ""
    activity.alternate_lat = None
    activity.alternate_lng = None
    activity.alternate_type = ""
    activity.alternate_place_id = ""
    activity.swap_reason = ""
    activity.swap_score_trace = None


async def withdraw_suggestion(db: AsyncSession, activity: Activity, outcome: str) -> None:
    """clear_suggestion() plus closing the open history row as `outcome`
    ("withdrawn" when the weather cleared, "discarded" when the user edited
    the activity). No commit."""
    await swap_history.resolve_open(db, activity.id, outcome)
    clear_suggestion(activity)


async def revert_activity(
    db: AsyncSession,
    activity: Activity,
    reason: str = "",
    score_trace: dict | None = None,
) -> None:
    """Undo a previous auto-swap once the weather that caused it has
    cleared (see auto_swap_service._check_revert). name/location were never
    touched by accept_swap, so they're already the original plan — only
    lat/lng/type (overwritten in place above with no other backup) need
    restoring here. `reason`/`score_trace` come from
    weather_rules.should_revert()'s dominant_metric/score_trace, kept for
    the same auditability reason suggest_swap() keeps swap_reason/
    swap_score_trace."""
    activity.alternate_categories = None
    activity.is_swapped = False
    activity.alternate_name = ""
    activity.alternate_location = ""
    activity.alternate_place_id = ""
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
    # The stored place check described the alternate. The original is the plan again, so check
    # it afresh (this is what brings back a "closed" warning it had before the swap).
    trip = await db.get(Trip, activity.trip_id)
    checked = await place_check.check_activity(
        activity.name, trip.destination if trip else "", activity.lat, activity.lng,
        activity.day_date, activity.time_slot,
    )
    for field, value in checked.items():
        setattr(activity, field, value)
    # Only outdoor activities are ever swap-eligible (see
    # auto_swap_service.run_auto_swap's Activity.type == "outdoor" filter),
    # so the pre-swap type is always known without needing its own backup.
    activity.type = "outdoor"
    await db.commit()
