"""generate_itinerary when a shortlist of real Google places is available."""
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from services import itinerary_places
from services.places_service import Place
from tests.test_itinerary import _create_trip, _get_activity_by_name

# _create_trip's default trip is Sat 1 Aug 2026 and Sun 2 Aug 2026.
SAT_SUN = (6, 0)  # Google day numbers: 0 = Sunday


def _place(pid, name, closed_days=()):
    days = [d for d in range(7) if d not in closed_days]
    names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    text = [f"{names[d]}: " + ("Closed" if d in closed_days else "10:00 AM – 5:00 PM") for d in range(7)]
    return Place(
        place_id=pid, name=name, address=f"{name}, London", lat=51.52, lng=-0.13,
        types=("museum",), business_status="OPERATIONAL",
        periods=tuple({"open": {"day": d, "hour": 10, "minute": 0}, "close": {"day": d, "hour": 17, "minute": 0}} for d in days),
        weekday_text=tuple(text[1:] + text[:1]),
    )


def _act(pid, name="Claude's name", slot="11:00 - 13:00", own_idea=False):
    return {"name": name, "type": "indoor", "time_slot": slot, "location": "Claude's address",
            "description": "Claude's description.", "lat": 1.0, "lng": 2.0,
            "weather_sensitivity": [], "categories": [], "place_id": pid, "own_idea": own_idea}


def _reply(*days):
    return MagicMock(content=[MagicMock(type="text", text=json.dumps({"days": [{"activities": list(d)} for d in days]}))])


def _fix_reply(*replacements):
    return MagicMock(content=[MagicMock(type="text", text=json.dumps({"replacements": list(replacements)}))])


def _replacement(slot, pid):
    return {"slot": slot, "place_id": pid, "type": "outdoor", "description": "Replacement description.",
            "weather_sensitivity": [], "categories": []}


def _setup(monkeypatch, candidates, *replies):
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=list(replies))
    monkeypatch.setattr("services.itinerary_service.settings.anthropic_api_key", "fake-key")
    monkeypatch.setattr("services.itinerary_service.anthropic.AsyncAnthropic", lambda **kw: client)

    async def fake_fetch(destination, lat, lng, num_days):
        return candidates
    monkeypatch.setattr(itinerary_places, "fetch_candidates", fake_fetch)
    return client


def _generate(auth_client, original_plan=None):
    trip_id = _create_trip(auth_client, original_plan=original_plan)
    response = auth_client.post(f"/api/trips/{trip_id}/itinerary/generate")
    assert response.status_code == 200, response.text
    return trip_id, response.json()


def test_a_listed_pick_is_saved_with_googles_real_details_and_a_verified_status(auth_client, monkeypatch):
    _setup(monkeypatch, [_place("g1", "British Museum")], _reply([_act("g1")], []))

    trip_id, body = _generate(auth_client)

    saved = _get_activity_by_name(trip_id, "British Museum")
    assert (saved.location, saved.lat, saved.lng, saved.place_id) == ("British Museum, London", 51.52, -0.13, "g1")
    assert saved.validation_status == "verified" and saved.validated_at is not None
    assert saved.description == "Claude's description."  # Claude still writes the description
    api = body["days"][0]["activities"][0]
    assert (api["place_id"], api["validation_status"]) == ("g1", "verified") and api["validation_note"]


def test_claude_is_given_the_list_a_stricter_instruction_and_a_schema_requiring_place_id(auth_client, monkeypatch):
    client = _setup(monkeypatch, [_place("g1", "British Museum")], _reply([_act("g1")], []))

    _generate(auth_client)

    kwargs = client.messages.create.call_args.kwargs
    assert "g1 | British Museum | British Museum, London | museum | daily 10:00 AM – 5:00 PM" in kwargs["messages"][0]["content"]
    assert "set place_id to its id exactly as listed" in kwargs["system"]
    assert "You plan London travel itineraries" in kwargs["system"]  # the original prompt is still there, first
    item = kwargs["output_config"]["format"]["schema"]["properties"]["days"]["items"]["properties"]["activities"]["items"]
    assert "place_id" in item["required"] and "own_idea" in item["required"]


def test_a_pick_closed_at_its_time_is_redone_and_the_replacement_is_saved(auth_client, monkeypatch):
    client = _setup(
        monkeypatch,
        [_place("sat_closed", "Closed On Saturdays", closed_days=(6,)), _place("good", "Open Gallery")],
        _reply([_act("sat_closed")], []),
        _fix_reply(_replacement(1, "good")),
    )

    trip_id, _ = _generate(auth_client)

    assert client.messages.create.await_count == 2
    saved = _get_activity_by_name(trip_id, "Open Gallery")
    assert saved.place_id == "good" and saved.validation_status == "verified"
    assert saved.type == "outdoor" and saved.description == "Replacement description."
    assert saved.time_slot == "11:00 - 13:00"


def test_a_pick_that_stays_closed_after_two_rounds_is_kept_and_flagged(auth_client, monkeypatch):
    still_bad = _fix_reply(_replacement(1, "sat_closed"))
    client = _setup(
        monkeypatch, [_place("sat_closed", "Closed On Saturdays", closed_days=(6,))],
        _reply([_act("sat_closed")], []), still_bad, still_bad,
    )

    trip_id, body = _generate(auth_client)

    assert client.messages.create.await_count == 3  # the plan plus two fix rounds, and no more
    saved = _get_activity_by_name(trip_id, "Closed On Saturdays")
    assert saved.validation_status in ("closed_that_day", "closed_at_time") and saved.validation_note
    assert body["days"][0]["activities"][0]["validation_status"] == saved.validation_status


def test_an_id_that_is_not_in_the_list_is_flagged_as_not_found_and_keeps_claudes_details(auth_client, monkeypatch):
    unusable = _fix_reply(_replacement(1, "still-made-up"))
    _setup(monkeypatch, [_place("g1", "Real Place")], _reply([_act("made-up", name="Invented Cafe")], []), unusable, unusable)

    trip_id, _ = _generate(auth_client)

    saved = _get_activity_by_name(trip_id, "Invented Cafe")
    assert saved.validation_status == "not_found" and saved.place_id == "" and saved.lat == 1.0


def test_when_the_fix_request_itself_fails_the_itinerary_is_still_saved(auth_client, monkeypatch):
    import anthropic
    _setup(
        monkeypatch, [_place("sat_closed", "Closed On Saturdays", closed_days=(6,))],
        _reply([_act("sat_closed")], []), anthropic.APIConnectionError(request=MagicMock()),
    )

    trip_id, body = _generate(auth_client)

    assert body["days"][0]["activities"][0]["validation_status"] != "verified"
    assert _get_activity_by_name(trip_id, "Closed On Saturdays").place_id == "sat_closed"


def test_without_a_shortlist_generation_is_exactly_as_before(auth_client, monkeypatch):
    plain = MagicMock(content=[MagicMock(type="text", text=json.dumps({"days": [{"activities": [{
        "name": "British Museum", "type": "indoor", "time_slot": "09:00 - 11:00", "location": "Great Russell St",
        "description": "Explore world history.", "lat": 51.5194, "lng": -0.127, "weather_sensitivity": [], "categories": [],
    }]}]}))])
    client = _setup(monkeypatch, [], plain)

    trip_id, _ = _generate(auth_client)

    kwargs = client.messages.create.call_args.kwargs
    assert "Real places you must choose from" not in kwargs["messages"][0]["content"]
    assert "place_id" not in kwargs["system"]
    item = kwargs["output_config"]["format"]["schema"]["properties"]["days"]["items"]["properties"]["activities"]["items"]
    assert "place_id" not in item["properties"]
    saved = _get_activity_by_name(trip_id, "British Museum")
    assert (saved.place_id, saved.validation_status, saved.validated_at) == ("", "", None)
    assert (saved.lat, saved.lng) == (51.5194, -0.127)  # Claude's own coordinates, untouched
    assert client.messages.create.await_count == 1


def _fake_lookup(monkeypatch, results):
    from services import places_service

    async def fake(query, *, lat, lng, radius_m=10000, limit=20):
        return results
    monkeypatch.setattr(places_service, "search_text", fake)


def test_the_travellers_idea_that_is_not_on_the_list_is_looked_up_and_kept(auth_client, monkeypatch):
    client = _setup(monkeypatch, [_place("g1", "British Museum")],
                    _reply([_act("g1"), _act("", name="Hampstead Heath", slot="14:00 - 16:00", own_idea=True)], []))
    _fake_lookup(monkeypatch, [_place("heath", "Hampstead Heath")])

    trip_id, _ = _generate(auth_client, original_plan="a walk on Hampstead Heath")

    saved = _get_activity_by_name(trip_id, "Hampstead Heath")
    assert (saved.place_id, saved.validation_status, saved.location) == ("heath", "verified", "Hampstead Heath, London")
    assert (saved.lat, saved.lng) == (51.52, -0.13)
    assert client.messages.create.await_count == 1
    assert "must always be included" in client.messages.create.call_args.kwargs["system"]


def test_the_travellers_idea_is_kept_and_flagged_not_replaced_when_it_is_closed(auth_client, monkeypatch):
    client = _setup(monkeypatch, [_place("g1", "British Museum")],
                    _reply([_act("", name="Hampstead Heath", slot="11:00 - 13:00", own_idea=True)], []))
    _fake_lookup(monkeypatch, [_place("heath", "Hampstead Heath", closed_days=(6,))])  # closed Saturdays

    trip_id, body = _generate(auth_client, original_plan="a walk on Hampstead Heath")

    saved = _get_activity_by_name(trip_id, "Hampstead Heath")
    assert saved.place_id == "heath" and saved.validation_status in ("closed_that_day", "closed_at_time")
    assert client.messages.create.await_count == 1  # never sent to be replaced


def test_the_travellers_idea_that_google_cannot_find_is_still_in_the_itinerary_and_left_unchecked(auth_client, monkeypatch):
    client = _setup(monkeypatch, [_place("g1", "British Museum")],
                    _reply([_act("", name="My Aunt's Allotment", own_idea=True)], []))
    _fake_lookup(monkeypatch, [])

    trip_id, _ = _generate(auth_client, original_plan="visit my aunt's allotment")

    saved = _get_activity_by_name(trip_id, "My Aunt's Allotment")
    # Not a finding: failing to look something up says nothing about it, so no warning is shown.
    assert (saved.validation_status, saved.validation_note, saved.place_id) == ("", "", "")
    assert client.messages.create.await_count == 1


def test_an_empty_place_id_is_not_allowed_when_the_traveller_gave_no_ideas(auth_client, monkeypatch):
    client = _setup(monkeypatch, [_place("good", "Open Gallery")],
                    _reply([_act("", name="Invented Cafe")], []), _fix_reply(_replacement(1, "good")))

    trip_id, _ = _generate(auth_client)  # no original_plan

    assert client.messages.create.await_count == 2  # treated as a failure and redone
    assert "must always be included" not in client.messages.create.call_args_list[0].kwargs["system"]
    assert _get_activity_by_name(trip_id, "Open Gallery").place_id == "good"


def test_a_venue_claude_invented_is_not_taken_for_the_travellers_idea_just_because_there_are_ideas(auth_client, monkeypatch):
    client = _setup(monkeypatch, [_place("good", "Open Gallery")],
                    _reply([_act("", name="Invented Cafe")], []), _fix_reply(_replacement(1, "good")))
    _fake_lookup(monkeypatch, [])

    trip_id, _ = _generate(auth_client, original_plan="a walk on Hampstead Heath")  # has ideas text, but Claude didn't flag this one

    assert client.messages.create.await_count == 2  # redone like any unlisted pick
    assert _get_activity_by_name(trip_id, "Open Gallery").place_id == "good"


def test_a_pick_flagged_as_an_idea_that_the_text_never_mentions_is_not_protected(auth_client, monkeypatch):
    client = _setup(monkeypatch, [_place("closed", "Closed Place", closed_days=(6,)), _place("good", "Open Gallery")],
                    _reply([_act("closed", own_idea=True)], []), _fix_reply(_replacement(1, "good")))

    trip_id, _ = _generate(auth_client, original_plan="I love street food")

    assert client.messages.create.await_count == 2  # the closed one was redone: the flag wasn't believed
    assert _get_activity_by_name(trip_id, "Open Gallery").place_id == "good"


def test_the_flag_is_never_saved_as_a_column(auth_client, monkeypatch):
    _setup(monkeypatch, [_place("g1", "British Museum")], _reply([_act("g1", own_idea=True)], []))
    trip_id, body = _generate(auth_client, original_plan="visit the British Museum")
    assert _get_activity_by_name(trip_id, "British Museum").validation_status == "verified"
    assert all("own_idea" not in a for d in body["days"] for a in d["activities"])
