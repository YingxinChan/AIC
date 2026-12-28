# Demo: Weather-Triggered Activity Swap

This is the step-by-step for showing the "itinerary reacts to weather" feature live — the swap happening on screen, plus the notification email arriving. Works the same way for any of the 7 conditions the app checks (rain, fog, wind, extreme heat, extreme cold, extreme UV, poor beach safety) — only Steps 1 and 3 differ by condition; everything else is identical.

## What you're demonstrating

The backend periodically re-checks the forecast for every upcoming trip. When a day is forecast to trigger any of the 7 weather conditions below, any **outdoor** activity still scheduled that day — and, for the 6 non-rain conditions, only if it's specifically tagged as vulnerable to that condition — gets a **suggested** swap for a real alternative nearby (Claude chooses it — from real places that are open at that time when a Google Places key is set, see below), and the trip owner gets an email. Nothing changes in the itinerary until the traveler **accepts** the suggestion in the app (or **rejects** it to keep the original plan). In production this runs on a schedule (every 3 hours); for a demo, you trigger it on demand instead of waiting.

The swap is an **in-place substitution, not a day-swap**: the same activity row keeps its `day_date` and `time_slot`, only its name/location/coordinates change. A rained-out picnic on Day 3 becomes a museum visit still on Day 3, same time slot — nothing ever moves to a different day.

**One thing to know before you set up a demo trip:** since itinerary *generation* is now weather-aware (it already avoids planning a vulnerable activity on a day the forecast already flags), a freshly generated itinerary for a day that's *already* known to be bad will just come back without anything vulnerable to swap. To reliably show the swap itself, you need a vulnerable activity that exists on a day *before* it was known to be affected. The setup below handles that by seeding the activity directly.

---

## The 7 conditions

| Condition | `id` | Signal checked | Threshold | Blanket or targeted? |
|---|---|---|---|---|
| Rain / thunderstorm | `rain` | `heavy_rain_warning`, `weather_code` | heavy rain forecast, or thunderstorm code | **Blanket** — affects any outdoor activity, no tag needed |
| Fog / poor visibility | `fog` | `visibility_km` | < 2km | Targeted — needs `view_dependent` |
| Wind | `wind` | `wind_level` | "Strong" or "Very Strong" | Targeted — needs `wind_exposed` |
| Extreme heat | `extreme_heat` | `temp_max` | ≥ 35°C | Targeted — needs `strenuous_outdoor` |
| Extreme cold | `extreme_cold` | `temp_min` | ≤ -5°C | Targeted — needs `strenuous_outdoor` |
| Extreme UV | `extreme_uv` | `uv_level` | "Very High" or "Extreme" | Targeted — needs `strenuous_outdoor` |
| Poor beach safety | `beach_safety` | `beach_safety_level` | "Poor" | Targeted — needs `beach` |

"Blanket" rules fire for any outdoor activity regardless of tags (rain works exactly as it always has). "Targeted" rules only fire for an activity whose `weather_sensitivity` includes that specific tag — an untagged outdoor activity on the same bad-fog day is left alone, only the tagged viewpoint activity gets swapped.

Rain has one extra refinement: if hourly forecast data is available and the activity's `time_slot` parses cleanly, it only swaps when a rainy hour actually overlaps that specific time slot (a 9am activity on a rainy morning is affected; a 2pm activity the same day, if the afternoon is clear, is not). Falls back to the whole-day blanket check when hourly data or a parseable time slot isn't available, so this can only narrow swaps relative to the simple version, never miss a genuinely rainy day.

---

## Prerequisites

- Backend running: `cd backend && source venv/bin/activate && uvicorn main:app --reload`
- `backend/.env` already has `GMAIL_USER`/`GMAIL_APP_PASSWORD` set — same shared credentials as the rest of the team, nothing to set up per demo.
- You don't need the Celery worker running for this — the trigger script below calls the same code the scheduled task does, directly.

---

## Step 1 — Find a real day matching your chosen condition

```bash
cd backend && source venv/bin/activate
python -c "
from services.weather_service import get_weather_prediction

LAT, LON = 51.5074, -0.1278  # swap in whichever of the 25 MVP cities you're demoing

for d in get_weather_prediction(LAT, LON):
    print(
        d['date'],
        '| rain:', d['heavy_rain_warning'], f\"({d['heavy_rain_probability']}%)\",
        '| fog:', d['visibility_km'], 'km',
        '| wind:', d['wind_level'],
        '| heat:', d['temp_max'], '°C max',
        '| cold:', d['temp_min'], '°C min',
        '| uv:', d['uv_level'],
        '| beach:', d['beach_safety_level'],
    )
"
```

Pick the date matching whichever condition you want to demo, using the thresholds table above. If nothing in the current 7-day forecast matches, try a different city — the 25 MVP cities span a wide enough climate range that extreme heat/cold/UV/beach conditions are more likely to show up somewhere (e.g. Athens or Istanbul for heat/UV, Oslo or Edinburgh for cold, Barcelona or Lisbon for beach) even when London doesn't have anything extreme that week. If genuinely nothing matches anywhere (this is common for extreme heat/cold outside their season), proceed anyway — Step 3 seeds the activity directly, so the swap logic itself doesn't depend on what Claude happened to generate, only on picking a date the live forecast actually flags.

## Step 2 — Create a trip + generate its itinerary (via the app, as normal)

In the browser: create a trip whose dates span the date you picked, then click **Generate Itinerary** as usual. This gives you a realistic-looking itinerary for the surrounding days.

## Step 3 — Seed one matching outdoor activity on that day

This is the step that guarantees there's something to swap, rather than hoping Claude happened to leave something vulnerable on that specific day. Replace `TRIP_ID`, the date, and — for a targeted condition — the `weather_sensitivity` tag from the table above (leave it as `""` for rain, since rain is blanket and doesn't need one):

```bash
cd backend && source venv/bin/activate
python -c "
import asyncio
from datetime import date
from core.database import AsyncSessionLocal
from models.activity import Activity

TRIP_ID = 123                     # <-- your trip's id
TARGET_DATE = date(2026, 8, 4)    # <-- the matching date from Step 1
WEATHER_SENSITIVITY = ''          # <-- '', 'view_dependent', 'wind_exposed', 'strenuous_outdoor', or 'beach'

async def seed():
    async with AsyncSessionLocal() as db:
        db.add(Activity(
            trip_id=TRIP_ID, day_date=TARGET_DATE,
            name='Primrose Hill Viewpoint', type='outdoor', time_slot='12:00 - 14:00',
            location='Primrose Hill, London',
            description='Panoramic view over the city skyline.',
            weather_sensitivity=WEATHER_SENSITIVITY,
        ))
        await db.commit()
        print('Seeded.')

asyncio.run(seed())
"
```

A few example activity/tag pairings if you want something more scenario-fitting than the default above:
- Fog (`view_dependent`): a viewpoint, rooftop bar, or scenic overlook.
- Wind (`wind_exposed`): a boat tour, cable car, or hot air balloon ride.
- Extreme heat/cold/UV (`strenuous_outdoor`): a long hike or all-day walking tour.
- Beach safety (`beach`): a beach day or coastal walk.

Refresh the itinerary page and check that day's tab — you should see the activity listed normally, with no suggestion yet.

## Step 4 — Trigger the check, live

```bash
cd backend && source venv/bin/activate
python scripts/trigger_weather_check.py
```

This prints exactly what got suggested (before → after, with the specific reason) and whether the digest email sent. It's the same code path as the real scheduled job — nothing is faked.

If you only want to show the swap without sending an email (e.g. rehearsing repeatedly), use `python scripts/run_auto_swap_once.py` instead — same swap logic, no email side effect.

## Step 5 — Show the result

- **In the app:** refresh the itinerary page, click that day's tab — the activity now shows an amber **Suggested change** box with the alternative and the specific reason (e.g. "Reduced visibility expected (0.8km) — the view would be ruined"), plus **Accept** and **Reject** buttons. The activity itself is still the original plan at this point.
  - **Accept** → the card flips to the before/after view (original struck through, new alternative, the normal "Swapped" badge), and the map pin and indoor/outdoor badge move to the new venue.
  - **Reject** → the original plan stays, with a small "Suggested swap declined" note and a **Suggest again** button. The scheduled check never re-suggests a rejected activity on its own; **Suggest again** brings the same suggestion back (no new Claude call). If the activity has been moved since and the venue isn't open at the new time, the suggestion is dropped instead, with a message.
  - **Suggest another** → Claude picks a *different* venue (never one already offered for that activity or already planned on the trip). Each card shows "Suggestion N of 3"; after the third the button disappears and the user can only accept or reject.
- **In the inbox:** the trip owner's email says a change is *suggested* and shows the day, the original activity, the new one, and the reason — same layout regardless of which condition triggered it. It links to the trip, where they accept or reject.

---

## Cleaning up after a rehearsal

If you seeded a demo trip/activity just for practice, remove it afterward so it doesn't clutter the shared dev database:

```bash
cd backend && source venv/bin/activate
python -c "
import asyncio
from sqlalchemy import delete
from core.database import AsyncSessionLocal
from models.trip import Trip

async def cleanup():
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Trip).where(Trip.id == 123))  # <-- your demo trip's id
        await db.commit()
        print('Removed.')

asyncio.run(cleanup())
"
```

(Deleting the `Trip` row cascades to its activities automatically.) Only delete a trip you created for this rehearsal — never a teammate's real trip.

---

## If nothing swaps

- `trigger_weather_check.py` prints `No swap suggestions or tips triggered` if there's no outdoor activity that hasn't already been suggested a swap (an activity with a pending, accepted, or rejected suggestion is skipped) on a day the forecast currently flags for any active condition. Re-check Step 1 — forecasts shift day to day, so a date that matched earlier may have cleared.
- Make sure the seeded activity's `type` is exactly `'outdoor'` and `day_date` matches a date within the trip's own date range.
- For a **targeted** condition (everything except rain), double-check `weather_sensitivity` on the seeded activity actually contains the matching tag — an untagged outdoor activity is correctly left alone even on a day that triggers the condition.
- For rain specifically: if the seeded activity's `time_slot` doesn't overlap the hourly-rainy window, it won't swap even on a heavy-rain day — either pick a time slot inside the rainy hours, or skip that refinement by not worrying about it (it only kicks in when hourly data is available).
- The forecast horizon is ~14 days out — a trip dated further in the future won't have a live forecast yet, so nothing will trigger no matter what.

## Where the user's answer is stored

The *current* state is on the `activities` row — no extra table needed for that. `swap_status` is `''` (never suggested), `'pending'`, `'accepted'` or `'rejected'`, with `swap_resolved_at` set when the user answers and `swap_attempts` counting Claude's suggestions in the current cycle (max 3, `swap_service.MAX_SWAP_ATTEMPTS`). A pending suggestion also keeps the alternative's pin and type in `alternate_lat` / `alternate_lng` / `alternate_type`, which only replace `lat` / `lng` / `type` on accept.

Endpoints (all under `/api/trips/{trip_id}/itinerary/activities/{activity_id}/swap/`): `accept`, `reject`, `another` (new Claude suggestion), `reopen` ("Suggest again").

Changing a card's **day** or **time** while a suggestion is pending withdraws it (its venue was only checked as open for the old slot); a declined suggestion stays declined after a time change. An accepted swap moves with the activity.

## Where the suggested venue comes from: Google Places

With `GOOGLE_PLACES_API_KEY` set, a suggestion is no longer a venue Claude made up. For each suggestion (the weather check's own, and "Suggest another") the backend:
1. runs 3 searches around the original activity — museums and galleries, top attractions, parks and gardens — so both indoor and outdoor options exist and Claude can match the weather reason;
2. keeps only places **open on that day at that time slot**, dropping permanently closed ones, the original venue, anything already planned elsewhere on the trip and anything the user declined (compared by meaning, so "British Museum" and "The British Museum" are the same place);
3. gives Claude up to 15 of them, with the original prompt unchanged, and has it pick one by place id;
4. saves Google's real name, address and map pin for the pick. A pick that isn't on the list gets one more try, then the request fails the same way a Claude error does (no suggestion, no attempt counted).

With no key, Google down, an unknown location, or fewer than 3 open places, it falls back to Claude's own suggestion exactly as before. Only places fully open for the slot are offered (a place open for just part of it is left out), so a swap suggestion shows no opening-hours note. Reverting a swap checks the original plan afresh.

Columns on `activities` that hold the result (all default to empty, so existing rows are untouched):

| Column | Meaning |
|---|---|
| `place_id` | Google's id for the place the card shows (kept indefinitely — Google allows this). After an accept it is the alternate's id; after a revert it is cleared. |
| `validation_status` | `verified`, `partly_open`, `closed_that_day`, `closed_at_time`, `permanently_closed`, `temporarily_closed`, `not_found`, or `''` (unchecked). Only a problem shows on the card. |
| `validation_note` | That day's opening hours as Google words them, e.g. "Monday: 10:00 AM – 5:00 PM". |
| `validated_at` | When it was checked. |
| `alternate_place_id` | The Google id of a pending suggestion's venue; clears with the rest of the suggestion. |

Places a user adds or edits by hand are looked up the same way but only **flagged**: their name, address and pin are never changed. Moving an accepted swap to another day or time rechecks its new venue.

**Open question before real users:** Google's [Places policies](https://developers.google.com/maps/documentation/places/web-service/policies) allow coordinates to be cached for 30 days at most, allow place ids to be kept indefinitely, say not to copy and save business names and addresses, and require attribution when content is shown. We currently store Google's name, address and coordinates permanently and show no attribution, so decide between keeping only the place id and fetching details for display, or using Google just for opening hours. Keep the key off until then.

## Analysing what people choose: `swap_suggestions`

Every Claude attempt is also written to `swap_suggestions` — one row per attempt, append-only, so nothing is overwritten. It stores the *place* (name, address, indoor/outdoor), not coordinates, plus what was planned, the weather reason/rule/score, the attempt number (1 = the weather check's own, 2–3 = "Suggest another"), the source (`auto` / `user`), and the outcome with timestamps:

| `outcome` | Meaning |
|---|---|
| `pending` | still waiting for the user |
| `accepted` / `rejected` | the user's answer |
| `replaced` | the user asked for another suggestion |
| `withdrawn` | the weather cleared before the user answered |
| `discarded` | the activity was edited/deleted, the itinerary regenerated, or the trip deleted |

`reopened_count` records how often a rejected suggestion was brought back with "Suggest again". `trip_id` / `activity_id` are set to NULL (not deleted) when the trip or activity goes away, and the planned-activity details are copied onto each row, so the history outlives the itinerary. Rows are deleted with the user's account (`ON DELETE CASCADE`). Example — acceptance rate by weather rule:

```sql
SELECT rule_id,
       count(*) FILTER (WHERE outcome = 'accepted')::float
         / NULLIF(count(*) FILTER (WHERE outcome IN ('accepted','rejected','replaced')), 0) AS acceptance_rate,
       count(*) AS attempts
FROM swap_suggestions
GROUP BY rule_id ORDER BY attempts DESC;
```
