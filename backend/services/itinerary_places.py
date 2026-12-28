"""Grounding itinerary generation in real places.

generate_itinerary() fetches a shortlist of real places (services/place_candidates.py),
shows it to Claude, and requires every activity to name one of them by id. This module
holds everything about that: the prompt text, the schema change, checking each pick
against the place's opening hours, asking Claude to redo slots that fail, and copying
the real name, address and coordinates onto the activity. Whenever Google can't supply a
usable shortlist the caller simply doesn't use any of it and generation works as before.
"""
import copy
import re
import json
import logging
import unicodedata
from datetime import date, datetime, timedelta

import anthropic

from services import activity_validation as av
from services import place_candidates, places_service
from services.places_service import Place, PlacesUnavailable

logger = logging.getLogger(__name__)

MAX_FIX_ROUNDS = 2
MIN_CANDIDATES_PER_DAY = 4  # the prompt asks for 3-4 a day; fewer places than that and Claude would have to repeat them
COLUMN_LIMIT = 255

SYSTEM_SUFFIX = (
    " The user message includes a list of real places, each with an id. Every activity must "
    "be one of those places: set place_id to its id exactly as listed, and never invent a "
    "place or an id. Use each place's opening hours to choose a day and time slot when it is "
    "open, and don't use the same place twice in this trip. Wherever these instructions ask "
    "you to use your own knowledge of an activity's location, use the listed place's name, "
    "address and coordinates instead. Set own_idea to true only for an activity the traveler "
    "explicitly asked for in their own ideas (never for something merely related to what they "
    "wrote, and never for something they said to avoid); set it to false for everything else."
)

# Added only when the traveller wrote their own ideas for the trip: those always get in.
OWN_IDEAS_EXCEPTION = (
    " The one exception: anything the traveler asked for in their own ideas must always be "
    "included, even if it isn't in the list. For those, set own_idea to true, set place_id to an "
    "empty string and give the place's real name as the activity name. Every other activity "
    "must use a listed place_id."
)
MAX_LOOKUPS = 6  # Google searches spent on looking up the traveller's own ideas


def system_suffix(has_own_ideas: bool) -> str:
    return SYSTEM_SUFFIX + (OWN_IDEAS_EXCEPTION if has_own_ideas else "")


# The part of an activity Claude has to redo when its first pick fails. The place's own
# name, address and coordinates come from Google, and the day and time slot stay put.
_REPLACEMENT_FIELDS = ("type", "description", "weather_sensitivity", "categories")


def with_place_id(schema: dict) -> dict:
    """A copy of the itinerary schema in which every activity also carries a place_id and an
    own_idea flag (true only for something the traveller explicitly asked for)."""
    out = copy.deepcopy(schema)
    item = out["properties"]["days"]["items"]["properties"]["activities"]["items"]
    item["properties"]["place_id"] = {"type": "string"}
    item["properties"]["own_idea"] = {"type": "boolean"}
    item["required"] = [*item["required"], "place_id", "own_idea"]
    return out


def replacement_schema(itinerary_schema: dict) -> dict:
    item = itinerary_schema["properties"]["days"]["items"]["properties"]["activities"]["items"]["properties"]
    props = {k: copy.deepcopy(item[k]) for k in _REPLACEMENT_FIELDS}
    props["slot"] = {"type": "integer"}
    props["place_id"] = {"type": "string"}
    required = ["slot", "place_id", *_REPLACEMENT_FIELDS]
    return {
        "type": "object",
        "properties": {"replacements": {"type": "array", "items": {
            "type": "object", "properties": props, "required": required, "additionalProperties": False,
        }}},
        "required": ["replacements"],
        "additionalProperties": False,
    }


async def fetch_candidates(destination: str, lat: float, lng: float, num_days: int) -> list[Place]:
    """The shortlist, or [] when there is no usable one (not configured, unknown trip
    location, Google failing, or too few places for the length of the trip)."""
    if not places_service.is_configured() or not (lat or lng):
        return []
    try:
        candidates = await place_candidates.build_candidates(destination, lat, lng)
    except PlacesUnavailable as exc:
        logger.warning("place candidates unavailable, generating without them: %s", exc)
        return []
    if len(candidates) < num_days * MIN_CANDIDATES_PER_DAY:
        logger.warning("only %d place candidates for %d days, generating without them", len(candidates), num_days)
        return []
    return candidates


def _hours_summary(place: Place) -> str:
    """'Mon-Thu 10:00 AM – 5:00 PM, Fri 10:00 AM – 8:30 PM' from Google's weekday text."""
    if place.periods is None or not place.weekday_text:
        return "hours unknown"
    runs: list[list] = []  # [first_day, last_day, hours]
    for text in place.weekday_text:
        day, _, hours = text.partition(": ")
        if runs and runs[-1][2] == hours:
            runs[-1][1] = day
        else:
            runs.append([day, day, hours])
    if len(runs) == 1:
        return f"daily {runs[0][2]}"
    return ", ".join(
        f"{a[:3]} {h}" if a == b else f"{a[:3]}-{b[:3]} {h}" for a, b, h in runs
    )


def _clean(text: str, limit: int) -> str:
    """One plain line: Google's text is business-supplied, so it must not be able to add
    lines, columns or instructions to the list we send to Claude."""
    flat = "".join(
        " " if c == "|" or c.isspace() or unicodedata.category(c).startswith("C") else c for c in str(text)
    )
    return " ".join(flat.split())[:limit]


_UNINFORMATIVE_TYPES = frozenset({"point_of_interest", "establishment"})


def format_candidates(candidates: list[Place]) -> str:
    lines = ["Real places you must choose from (id | name | address | type | opening hours):"]
    for p in candidates:
        kinds = [t for t in p.types if t not in _UNINFORMATIVE_TYPES][:2]
        kind = _clean(", ".join(t.replace("_", " ") for t in kinds), 60) or "place"
        lines.append(
            f"{p.place_id} | {_clean(p.name, 80)} | {_clean(p.address, 120)} | {kind} | "
            f"{_clean(_hours_summary(p), 160)}"
        )
    return "\n".join(lines)


def prompt_block(candidates: list[Place]) -> str:
    return " " + format_candidates(candidates)


def _problem(activity: dict, day: date, by_id: dict[str, Place]) -> str:
    """Why this pick can't be used as it is ('' = fine)."""
    place = by_id.get(activity.get("place_id", ""))
    if place is None:
        return "it is not one of the listed places"
    check = av.check_hours(place, day, activity["time_slot"])
    if check.status in av.FAILING_STATUSES:
        return check.note or check.status.replace("_", " ")
    return ""


def find_failures(
    data: dict, start: date, num_days: int, by_id: dict[str, Place], skip: frozenset | set = frozenset(),
) -> list[tuple[int, int, str]]:
    """(day index, activity index, problem) for every pick that isn't usable. Positions in
    `skip` (the traveller's own ideas) are never reported: they are kept as they are."""
    failures = []
    # A place can only be in the trip once. The traveller's own ideas keep theirs, so a
    # repeat of one is what gets redone.
    seen = {
        pid for d, day in enumerate(data["days"][:num_days]) for a, activity in enumerate(day["activities"])
        if (d, a) in skip and (pid := activity.get("place_id"))
    }
    for d, day in enumerate(data["days"][:num_days]):
        day_date = start + timedelta(days=d)
        for a, activity in enumerate(day["activities"]):
            if (d, a) in skip:
                continue
            problem = _problem(activity, day_date, by_id)
            pid = activity.get("place_id", "")
            if not problem and pid in seen:
                problem = "this place is already planned elsewhere in the trip"
            if pid and not problem:
                seen.add(pid)
            if problem:
                failures.append((d, a, problem))
    return failures


# Little connecting words, dropped before comparing names.
_STOP = frozenset({
    "the", "and", "for", "with", "del", "des", "los", "las", "les", "von", "van", "der", "die", "das",
    "dei", "delle", "della", "dos", "aux", "sur", "par", "una", "uno",
})
# Words that name a *kind* of place. Sharing one says nothing about which place it is
# ("Hampstead Heath market" is not "Camden Market"), so they never count as a match on
# their own. Includes a few of the common words in other languages.
_GENERIC = frozenset({
    "park", "parks", "parc", "parque", "garden", "gardens", "jardin", "museum", "museums", "museo", "musee",
    "gallery", "galleries", "market", "markets", "mercado", "marche", "church", "cathedral", "catedral",
    "basilica", "abbey", "castle", "chateau", "tower", "torre", "bridge", "square", "plaza", "piazza",
    "place", "palace", "palacio", "palais", "hall", "house", "hotel", "restaurant", "cafe", "bar", "pub",
    "street", "road", "avenue", "theatre", "theater", "centre", "center", "national", "royal", "old", "new",
    "city", "town", "beach", "playa", "lake", "river", "zoo", "station", "stadium", "opera",
})


# The kind of place a word names, so "Victoria Park" and "Victoria Station" (different kinds)
# are told apart while "Museo del Prado" and "Prado Museum" (the same kind) are not.
_KIND = {
    "park": "park", "parks": "park", "parc": "park", "parque": "park",
    "garden": "garden", "gardens": "garden", "jardin": "garden",
    "museum": "museum", "museums": "museum", "museo": "museum", "musee": "museum",
    "gallery": "gallery", "galleries": "gallery",
    "market": "market", "markets": "market", "mercado": "market", "marche": "market",
    "church": "church", "cathedral": "cathedral", "catedral": "cathedral", "basilica": "basilica", "abbey": "abbey",
    "castle": "castle", "chateau": "castle", "tower": "tower", "torre": "tower", "bridge": "bridge",
    "square": "square", "plaza": "square", "piazza": "square",
    "palace": "palace", "palacio": "palace", "palais": "palace",
    "hall": "hall", "house": "house", "hotel": "hotel", "restaurant": "restaurant", "cafe": "cafe",
    "bar": "bar", "pub": "pub", "street": "street", "road": "street", "avenue": "street",
    "theatre": "theatre", "theater": "theatre", "centre": "centre", "center": "centre",
    "beach": "beach", "playa": "beach", "lake": "lake", "river": "river", "zoo": "zoo",
    "station": "station", "stadium": "stadium", "opera": "opera", "place": "place",
}


def _kinds(tokens: frozenset[str]) -> frozenset[str]:
    return frozenset(_KIND[w] for w in tokens if w in _KIND)


def _tokens(text: str) -> frozenset[str]:
    """Lower-case words without accents or punctuation: "Basílica de la Sagrada Família"
    becomes {basilica, sagrada, familia}."""
    plain = unicodedata.normalize("NFKD", text or "")
    plain = "".join(c if c.isalnum() else " " for c in plain if not unicodedata.combining(c))
    return frozenset(w for w in plain.lower().split() if len(w) >= 3 and w not in _STOP)


def _initials(name: str) -> set[str]:
    """What a name could be abbreviated to: the first letters of its words ("Victoria and
    Albert Museum" -> "vam", or "va" without the kind-of-place word), skipping little words."""
    words = [w for w in re.split(r"[^a-z]+", _fold(name)) if w and w not in _STOP]
    distinctive = [w for w in words if w not in _GENERIC]
    return {"".join(w[0] for w in group) for group in (words, distinctive) if len(group) >= 2}


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def _abbreviates(text: str, name: str) -> bool:
    """Does `text` use an abbreviation of `name`, as in "V&A" for the Victoria and Albert Museum?
    Only short all-capitals words count ("V&A", "MoMA", "BM"), never an ordinary word."""
    initials = _initials(name)
    if not initials:
        return False
    for word in re.findall(r"[A-Za-z][A-Za-z&.]{1,6}", text):
        letters = re.sub(r"[^A-Za-z]", "", word)
        capitals = sum(c.isupper() for c in word)
        if 2 <= len(letters) <= 5 and capitals >= 2 and letters.lower() in initials:
            return True
    return False


def same_place(wanted: str, found: str, destination: str = "") -> bool:
    """Is the place Google found the one the traveller named? Names match when they have the
    same distinctive words, or when one has at least two and the other contains all of them
    ("Hampstead Heath" and "Hampstead Heath Ponds"). The kind-of-place words and the
    destination's own name are ignored, so "Hyde Park" never matches "Regent's Park", "Tower of
    London" never matches "London Eye", and a single shared word never matches ("Hampstead
    Heath" is not "Hampstead Theatre", "Borough Market" is not "Borough Tap House"). With
    nothing distinctive on either side only an exact match counts."""
    if _abbreviates(wanted, found) or _abbreviates(found, wanted):
        return True
    a, b = _tokens(wanted), _tokens(found)
    if not a or not b:
        return False
    if a == b:
        return True
    kinds_a, kinds_b = _kinds(a), _kinds(b)
    if kinds_a and kinds_b and kinds_a != kinds_b:
        return False  # "Victoria Park" is not "Victoria Station", "Kew Gardens" is not "Kew Palace"
    generic = _GENERIC | _tokens(destination)
    distinctive_a, distinctive_b = a - generic, b - generic
    if not distinctive_a or not distinctive_b:
        return False
    if distinctive_a == distinctive_b:
        return True
    smaller, larger = sorted((distinctive_a, distinctive_b), key=len)
    return len(smaller) >= 2 and smaller <= larger


def mentioned_in(text: str, name: str, destination: str = "") -> bool:
    """Does the traveller's free text mention this place? True when every distinctive word of
    its name appears in the text (every word, for a name made only of kind-of-place words such
    as "Tower Bridge"). Errs towards yes: the worst case is a place that is kept and flagged
    instead of replaced."""
    if _abbreviates(text, name):
        return True
    needed = (_tokens(name) - _GENERIC - _tokens(destination)) or _tokens(name)
    return bool(needed) and needed <= _tokens(text)


def _shares_a_word(text: str, name: str, destination: str = "") -> bool:
    """Does the free-text name share a distinctive word with what the traveller wrote?"""
    words = (_tokens(name) - _GENERIC - _tokens(destination)) or _tokens(name)
    return bool(words & _tokens(text))


def own_idea_positions(
    data: dict, num_days: int, by_id: dict[str, Place], own_ideas: str, destination: str,
) -> set[tuple[int, int]]:
    """Positions of the activities that are things the traveller asked for in their own ideas.
    Claude says which ones (own_idea), and the code only believes it when the traveller's text
    really mentions the place, so "British food" doesn't protect the British Museum and a venue
    Claude invented isn't taken for the traveller's. These are never redone or replaced, only
    checked and flagged."""
    positions: set[tuple[int, int]] = set()
    if not own_ideas:
        return positions
    for d, day in enumerate(data["days"][:num_days]):
        for a, activity in enumerate(day["activities"]):
            if activity.get("own_idea") is not True:
                continue
            place = by_id.get(activity.get("place_id", ""))
            if place:
                plausible = mentioned_in(own_ideas, place.name, destination)
            else:
                plausible = _shares_a_word(own_ideas, activity.get("name", ""), destination)
            if plausible:
                positions.add((d, a))
    return positions


def km_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distance in km between two (lat, lng) points."""
    from math import asin, cos, radians, sin, sqrt
    (lat1, lng1), (lat2, lng2) = a, b
    h = sin(radians(lat2 - lat1) / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(radians(lng2 - lng1) / 2) ** 2
    return 12742 * asin(sqrt(h))


def best_match(
    wanted: str, places: list[Place], destination: str = "", near: tuple[float, float] | None = None,
) -> Place | None:
    """The result that is the place the traveller named: an exact name if there is one,
    otherwise the first that matches loosely. Several branches of a chain match the same name,
    so with `near` the one closest to that point wins."""
    matches = [p for p in places if same_place(wanted, p.name, destination)]
    exact = [p for p in matches if _tokens(wanted) == _tokens(p.name)]
    pool = exact or matches
    if not pool:
        return None
    if near and len(pool) > 1:
        pool = sorted(pool, key=lambda p: km_between(near, (p.lat, p.lng)))
    return pool[0]


async def resolve_unlisted(
    data: dict, num_days: int, destination: str, lat: float, lng: float, by_id: dict[str, Place],
    positions: set[tuple[int, int]],
) -> None:
    """Look up the traveller's own ideas that have no listed place id on Google, so they get a
    real address, pin and opening hours. Only `positions` (see own_idea_positions) are looked
    at; they are never redone or replaced, only checked and flagged."""
    lookups = 0
    near = (lat, lng) if (lat or lng) else None
    for d, a in sorted(positions):
        if d >= num_days:
            continue
        activity = data["days"][d]["activities"][a]
        if activity.get("place_id") or lookups >= MAX_LOOKUPS or not activity.get("name"):
            continue
        lookups += 1
        try:
            found = await places_service.search_text(
                f'{activity["name"]} {destination}', lat=lat, lng=lng, radius_m=25000, limit=3,
            )
        except PlacesUnavailable as exc:
            logger.warning("looking up the traveller's idea failed: %s", exc)
            continue
        match = best_match(activity["name"], found, destination, near)
        if match:
            by_id[match.place_id] = match
            activity["place_id"] = match.place_id


def _fix_prompt(data: dict, failures: list[tuple[int, int, str]], candidates_text: str, own_ideas: str = "") -> str:
    used = sorted({
        by for day in data["days"] for activity in day["activities"]
        if (by := activity.get("name"))
    })
    lines = [
        "Some activities in this trip's itinerary can't be used as planned. For each numbered slot "
        "below, choose a different place from the list that is open at that day and time, keep it "
        "reasonably close to the other plans that day, and keep the same kind of slot "
        "(for example a meal stays a meal). Don't reuse a place already in the trip.",
        "",
    ]
    for n, (d, a, problem) in enumerate(failures, start=1):
        day = data["days"][d]["activities"]
        others = ", ".join(x["name"] for i, x in enumerate(day) if i != a) or "none"
        lines.append(
            f'Slot {n}: day {d + 1}, {day[a]["time_slot"]}, was "{day[a]["name"]}" — {problem}. '
            f"Other plans that day: {others}."
        )
    if own_ideas:
        lines += [
            "",
            f'The traveler asked for these in their own ideas: "{own_ideas}". If a failing place is one '
            "of them, keep it: reply with the same place_id instead of replacing it.",
        ]
    lines += ["", "Places already used in this trip: " + ", ".join(used), "", candidates_text]
    return "\n".join(lines)


async def regenerate_failed(
    client, *, model: str, system_prompt: str, itinerary_schema: dict, data: dict, start: date,
    num_days: int, by_id: dict[str, Place], candidates_text: str, skip: set | frozenset = frozenset(),
    own_ideas: str = "",
) -> None:
    """Ask Claude to redo the picks that failed, up to MAX_FIX_ROUNDS times, editing data in
    place. Never raises: if Claude can't help, whatever is left is kept and flagged on save."""
    schema = replacement_schema(itinerary_schema)
    for _ in range(MAX_FIX_ROUNDS):
        failures = find_failures(data, start, num_days, by_id, skip)
        if not failures:
            return
        try:
            response = await client.messages.create(
                model=model,
                max_tokens=min(600 + 400 * len(failures), 4096),
                system=system_prompt,
                messages=[{"role": "user", "content": _fix_prompt(data, failures, candidates_text, own_ideas)}],
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
            text = next(block.text for block in response.content if block.type == "text")
            replacements = json.loads(text)["replacements"]
        except (anthropic.APIError, StopIteration, KeyError, TypeError, ValueError) as exc:
            logger.warning("regenerating failed slots did not work (%s)", type(exc).__name__)
            return
        if not isinstance(replacements, list):
            logger.warning("regenerating failed slots returned an unexpected shape")
            return
        seen: set[int] = set()
        for r in replacements:
            if not isinstance(r, dict):
                continue
            slot = r.get("slot")
            if not isinstance(slot, int) or not 1 <= slot <= len(failures) or slot in seen:
                continue
            seen.add(slot)
            d, a, _ = failures[slot - 1]
            activity = data["days"][d]["activities"][a]
            # Applied whole or not at all: an answer that isn't a listed place, or repeats one
            # already in the trip, leaves the original pick exactly as it was.
            place = by_id.get(r.get("place_id", ""))
            elsewhere = {
                other.get("place_id") for day in data["days"][:num_days] for other in day["activities"]
                if other is not activity
            }
            if place is None or place.place_id in elsewhere:
                continue
            activity["place_id"] = place.place_id
            for field in _REPLACEMENT_FIELDS:
                if field in r:
                    activity[field] = r[field]
            activity["name"] = place.name  # so a later round doesn't think it is still the old one


def finalize(activity: dict, day: date, by_id: dict[str, Place], own_idea: bool = False) -> None:
    """Turn a picked activity into the fields we save: the real name, address and coordinates
    from Google plus the check result. A pick that isn't a listed place keeps Claude's own
    description of it and is flagged as not found. The traveller's own idea that we couldn't
    match (the lookup was skipped, Google failed, or it isn't a place) is left unchecked and
    silent instead: failing to look something up isn't a finding about it."""
    activity.pop("own_idea", None)  # Claude's flag, not a column
    place = by_id.get(activity.pop("place_id", ""))
    now = datetime.utcnow()
    if place is None and own_idea:
        activity.update(place_id="", validation_status="", validation_note="", validated_at=None)
        return
    if place is None:
        activity.update(
            place_id="", validation_status=av.NOT_FOUND,
            validation_note="We couldn't confirm this place exists.", validated_at=now,
        )
        return
    check = av.check_hours(place, day, activity["time_slot"])
    activity.update(
        name=place.name[:COLUMN_LIMIT], location=place.address[:COLUMN_LIMIT],
        lat=place.lat, lng=place.lng, place_id=place.place_id,
        validation_status=check.status, validation_note=check.note[:COLUMN_LIMIT], validated_at=now,
    )
