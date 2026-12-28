import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

from models.activity import Activity
from models.trip import Trip
from services import swap_service


def _mock_claude(monkeypatch, alternate=None):
    alternate = alternate or {
        "name": "British Museum", "location": "Great Russell St",
        "lat": 51.5194, "lng": -0.1270, "type": "indoor",
    }
    fake_block = MagicMock(type="text", text=json.dumps(alternate))
    fake_response = MagicMock(content=[fake_block])
    mock_client = MagicMock()
    mock_client.messages.create = AsyncMock(return_value=fake_response)
    monkeypatch.setattr("services.swap_service.settings.anthropic_api_key", "fake-key")
    monkeypatch.setattr("services.swap_service.anthropic.AsyncAnthropic", lambda **kwargs: mock_client)
    return mock_client


def _activity(**overrides):
    defaults = dict(
        id=1, trip_id=1, name="Hyde Park Walk", type="outdoor",
        time_slot="10:00 - 12:00", location="Hyde Park",
        lat=51.5073, lng=-0.1657,  # Hyde Park's real coordinates
    )
    defaults.update(overrides)
    return Activity(**defaults)


def _trip(**overrides):
    defaults = dict(id=1, user_id=1, name="Test Trip", destination="London")
    defaults.update(overrides)
    return Trip(**defaults)


def test_prompt_excludes_other_planned_activities(monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    activity = _activity()
    trip = _trip()

    asyncio.run(swap_service.find_alternative_activity(
        activity, trip, "Heavy rain expected (80% chance)",
        exclude_names=["British Museum", "Tower of London"],
    ))

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "British Museum" in prompt
    assert "Tower of London" in prompt
    assert "Do not suggest" in prompt


def _system_prompt(mock_client):
    return mock_client.messages.create.call_args.kwargs["system"]


def test_prompt_names_declined_venues_for_suggest_another(monkeypatch):
    mock_client = _mock_claude(monkeypatch)

    asyncio.run(swap_service.find_alternative_activity(
        _activity(), _trip(), "Heavy rain expected (80% chance)",
        exclude_names=["British Museum", "Science Museum", "Tower of London"],
        declined_names=["British Museum", "Science Museum"],
    ))

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "declined: British Museum, Science Museum" in prompt
    # The rest of the trip is still excluded too, not only the declined ones.
    assert "Tower of London" in prompt
    assert swap_service.DECLINED_GUIDANCE in _system_prompt(mock_client)


def test_suggest_another_prompt_keeps_every_original_requirement(monkeypatch):
    # Asking for "different" must not loosen the base rules: still nearby the
    # original, same time slot, a real venue in the destination, indoor for
    # general weather. The declined text is appended after, never in place.
    normal = _mock_claude(monkeypatch)
    asyncio.run(swap_service.find_alternative_activity(_activity(), _trip(), "Heavy rain expected (80% chance)"))
    base_system = _system_prompt(normal)

    another = _mock_claude(monkeypatch)
    asyncio.run(swap_service.find_alternative_activity(
        _activity(), _trip(), "Heavy rain expected (80% chance)", declined_names=["British Museum"],
    ))
    system = _system_prompt(another)

    assert system.startswith(base_system)
    assert system == base_system + swap_service.DECLINED_GUIDANCE
    for requirement in ("reasonably close to the original activity's location", "same time slot",
                        "real place actually located in London", "Choose indoor if the problem is weather generally"):
        assert requirement in system
    guidance = swap_service.DECLINED_GUIDANCE
    assert "Every requirement above still applies unchanged" in guidance
    assert "reasonably close to the original activity's location" in guidance
    assert "different part of the city" not in guidance


def test_suggest_another_request_is_built_from_the_original_activity_not_the_last_suggestion(monkeypatch):
    # "Nearby" and "same time slot" must stay anchored to the ORIGINAL
    # activity: name/location are never overwritten by a swap, so even after
    # several rounds the request still names the original place, slot, reason
    # and destination — the previous suggestion only appears as "declined".
    mock_client = _mock_claude(monkeypatch)
    activity = _activity(
        name="Camden Market Stroll", location="Camden Market, London", time_slot="15:00 - 17:00",
        alternate_name="Camden Arts Centre", alternate_location="Arkwright Rd, London",
    )

    asyncio.run(swap_service.find_alternative_activity(
        activity, _trip(destination="London"), "Heavy rain expected (80% chance)",
        exclude_names=["Camden Arts Centre"], declined_names=["Camden Arts Centre"],
    ))

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert prompt.startswith(
        'The activity "Camden Market Stroll" at "Camden Market, London" (time slot 15:00 - 17:00) '
        'is affected by this: Heavy rain expected (80% chance). Suggest one real alternative '
        'nearby in London that avoids this specific problem.'
    )
    assert "Arkwright Rd" not in prompt  # the last suggestion's address is never used as the anchor
    assert "declined: Camden Arts Centre" in prompt


def test_first_suggestion_prompt_has_no_declined_text(monkeypatch):
    mock_client = _mock_claude(monkeypatch)

    asyncio.run(swap_service.find_alternative_activity(
        _activity(), _trip(), "Heavy rain expected (80% chance)", exclude_names=["Tower of London"],
    ))

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "declined" not in prompt
    assert swap_service.DECLINED_GUIDANCE not in _system_prompt(mock_client)


def test_declined_names_never_include_the_activity_being_swapped_itself(monkeypatch):
    mock_client = _mock_claude(monkeypatch)

    asyncio.run(swap_service.find_alternative_activity(
        _activity(name="Hyde Park Walk"), _trip(), "Heavy rain expected (80% chance)",
        declined_names=["Hyde Park Walk"],
    ))

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "declined" not in prompt  # nothing left to list once its own name is dropped


def test_prompt_omits_exclusion_text_when_nothing_else_planned(monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    activity = _activity()
    trip = _trip()

    asyncio.run(swap_service.find_alternative_activity(activity, trip, "Heavy rain expected (80% chance)"))

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Do not suggest" not in prompt


def test_prompt_never_excludes_the_activity_being_swapped_itself(monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    activity = _activity(name="Hyde Park Walk")
    trip = _trip()

    # exclude_names includes the activity's own (pre-swap) name, as it would
    # when auto_swap_service builds it from the full trip roster
    asyncio.run(swap_service.find_alternative_activity(
        activity, trip, "Heavy rain expected (80% chance)",
        exclude_names=["Hyde Park Walk", "British Museum"],
    ))

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "British Museum" in prompt
    assert "Do not suggest" in prompt
    # its own name shouldn't appear in the exclusion clause
    exclusion_clause = prompt.split("already includes: ")[1]
    assert "Hyde Park Walk" not in exclusion_clause


def test_prompt_includes_the_trigger_reason(monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    activity = _activity()
    trip = _trip()

    asyncio.run(swap_service.find_alternative_activity(
        activity, trip, "Reduced visibility expected (900m) — the view would be ruined"
    ))

    prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "Reduced visibility expected (900m) — the view would be ruined" in prompt


def test_system_prompt_allows_indoor_or_different_outdoor_alternative(monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    activity = _activity()
    trip = _trip()

    asyncio.run(swap_service.find_alternative_activity(activity, trip, "Strong winds expected"))

    system_prompt = mock_client.messages.create.call_args.kwargs["system"]
    assert "indoor" in system_prompt
    assert "different outdoor spot" in system_prompt


def test_alternative_request_asks_for_coordinates(monkeypatch):
    mock_client = _mock_claude(monkeypatch)
    activity = _activity()
    trip = _trip()

    asyncio.run(swap_service.find_alternative_activity(activity, trip, "Heavy rain expected (80% chance)"))

    system_prompt = mock_client.messages.create.call_args.kwargs["system"]
    assert "latitude" in system_prompt and "longitude" in system_prompt


def test_alternative_request_asks_for_indoor_or_outdoor_matching_its_own_choice(monkeypatch):
    # Regression test: the system prompt already tells Claude it can pick
    # indoor OR a different outdoor spot — but never asked it to report back
    # which one it actually picked, so callers had no way to know without
    # assuming indoor every time (see the frontend bug this was found from).
    mock_client = _mock_claude(monkeypatch)
    activity = _activity()
    trip = _trip()

    asyncio.run(swap_service.find_alternative_activity(activity, trip, "Strong winds expected"))

    system_prompt = mock_client.messages.create.call_args.kwargs["system"]
    assert "indoor or outdoor" in system_prompt
    assert "not always indoor" in system_prompt


def test_find_alternative_activity_returns_the_alternates_coordinates(monkeypatch):
    _mock_claude(monkeypatch, alternate={
        "name": "British Museum", "location": "Great Russell St",
        "lat": 51.5194, "lng": -0.1270, "type": "indoor",
    })
    activity = _activity()
    trip = _trip()

    alternate = asyncio.run(
        swap_service.find_alternative_activity(activity, trip, "Heavy rain expected (80% chance)")
    )

    assert alternate["lat"] == 51.5194
    assert alternate["lng"] == -0.1270


_INDOOR_ALTERNATE = {
    "name": "British Museum", "location": "Great Russell St",
    "lat": 51.5194, "lng": -0.1270, "type": "indoor",
}


def _suggested(**overrides):
    activity = _activity(type="outdoor")
    asyncio.run(swap_service.suggest_swap(
        AsyncMock(), activity, overrides.get("alternate", _INDOOR_ALTERNATE), "Heavy rain expected",
        {"scores": {"rain": 90}},
    ))
    return activity


def test_suggest_swap_records_a_pending_suggestion_without_touching_the_plan():
    activity = _activity(type="outdoor")  # Hyde Park's real coordinates

    asyncio.run(swap_service.suggest_swap(
        AsyncMock(), activity, _INDOOR_ALTERNATE, "Heavy rain expected", {"scores": {"rain": 90}},
    ))

    assert activity.swap_status == "pending"
    assert activity.alternate_name == "British Museum"
    assert activity.alternate_location == "Great Russell St"
    assert (activity.alternate_lat, activity.alternate_lng) == (51.5194, -0.1270)
    assert activity.alternate_type == "indoor"
    assert activity.swap_reason == "Heavy rain expected"
    assert activity.swap_score_trace == {"scores": {"rain": 90}}
    # The itinerary itself is unchanged until the user accepts.
    assert not activity.is_swapped  # unsaved row: None, not False
    assert activity.type == "outdoor"
    assert (activity.lat, activity.lng) == (51.5073, -0.1657)
    assert activity.swapped_at is None


def test_accept_swap_moves_the_map_pin_to_the_alternates_coordinates():
    # Regression test (carried over from apply_swap): lat/lng used to stay
    # on the original, so the map pin silently showed the wrong location
    # under the new activity's label.
    activity = _suggested()

    asyncio.run(swap_service.accept_swap(AsyncMock(), activity))

    assert (activity.lat, activity.lng) == (51.5194, -0.1270)
    assert (activity.original_lat, activity.original_lng) == (51.5073, -0.1657)


def test_accept_swap_updates_the_activity_type_to_match_the_alternative():
    # Regression test (carried over): `type` must follow the alternate's real
    # indoor/outdoor value rather than staying "outdoor" forever.
    activity = _suggested()

    asyncio.run(swap_service.accept_swap(AsyncMock(), activity))

    assert activity.type == "indoor"


def test_accept_swap_keeps_type_outdoor_when_the_alternative_is_also_outdoor():
    # A wind/fog/heat/etc. swap can legitimately pick a different outdoor
    # activity instead of forcing indoor — type must reflect that too.
    activity = _suggested(alternate={
        "name": "Regent's Park Walk", "location": "Regent's Park",
        "lat": 51.5313, "lng": -0.1570, "type": "outdoor",
    })

    asyncio.run(swap_service.accept_swap(AsyncMock(), activity))

    assert activity.type == "outdoor"


def test_accept_swap_marks_it_applied_and_records_the_outcome():
    activity = _suggested()
    activity.is_reverted = True

    asyncio.run(swap_service.accept_swap(AsyncMock(), activity))

    assert activity.is_swapped is True
    assert activity.swap_status == "accepted"
    assert activity.swap_resolved_at is not None
    assert activity.swapped_at is not None
    assert activity.is_reverted is False


def test_reject_swap_keeps_the_original_plan_and_records_the_outcome():
    activity = _suggested(alternate={**_INDOOR_ALTERNATE, "categories": ["architecture"]})
    assert activity.alternate_categories == ["architecture"]

    asyncio.run(swap_service.reject_swap(AsyncMock(), activity))

    assert activity.alternate_categories == ["architecture"]
    assert activity.swap_status == "rejected"
    assert activity.swap_resolved_at is not None
    assert not activity.is_swapped  # unsaved row: None, not False
    assert activity.type == "outdoor"
    assert (activity.lat, activity.lng) == (51.5073, -0.1657)
    # The declined alternate stays on the row as a record of the outcome.
    assert activity.alternate_name == "British Museum"


def test_rejected_suggestion_keeps_venue_and_categories_through_reopen_and_accept():
    activity = _activity(is_swapped=False, original_categories=["nature_parks"])
    db = _db()
    alternate = {**_INDOOR_ALTERNATE, "categories": ["art_museums", "architecture"]}
    asyncio.run(swap_service.suggest_swap(db, activity, alternate, "Heavy rain"))

    def check_plan(status):
        assert activity.swap_status == status
        assert (activity.name, activity.location) == ("Hyde Park Walk", "Hyde Park")
        assert activity.original_categories == ["nature_parks"]
        assert (activity.alternate_name, activity.alternate_location) == ("British Museum", "Great Russell St")
        assert activity.alternate_categories == ["art_museums", "architecture"]
        assert activity.swap_attempts == 1
        if status == "accepted":
            assert activity.is_swapped
            assert (activity.type, activity.lat, activity.lng) == ("indoor", 51.5194, -0.1270)
        else:
            assert not activity.is_swapped
            assert (activity.type, activity.lat, activity.lng) == ("outdoor", 51.5073, -0.1657)

    check_plan("pending")
    asyncio.run(swap_service.reject_swap(db, activity))
    check_plan("rejected")
    asyncio.run(swap_service.reopen_swap(db, activity))
    check_plan("pending")
    asyncio.run(swap_service.accept_swap(db, activity))
    check_plan("accepted")


def test_new_suggestion_with_invalid_categories_drops_previous_classification():
    activity = _suggested(alternate={**_INDOOR_ALTERNATE, "categories": ["architecture"]})
    alternate = {**_INDOOR_ALTERNATE, "categories": ["architecture", "retired_category"]}
    asyncio.run(swap_service.suggest_swap(_db(), activity, alternate, "Heavy rain"))
    assert activity.swap_status == "pending"
    assert activity.alternate_categories is None


def test_clear_suggestion_resets_every_suggestion_field():
    activity = _suggested(alternate={**_INDOOR_ALTERNATE, "categories": ["architecture"]})
    swap_service.clear_suggestion(activity)
    assert activity.alternate_categories is None

    assert activity.swap_status == ""
    assert activity.swap_resolved_at is None
    assert activity.alternate_name == ""
    assert activity.alternate_location == ""
    assert activity.alternate_lat is None
    assert activity.alternate_lng is None
    assert activity.alternate_type == ""
    assert activity.swap_reason == ""
    assert activity.swap_score_trace is None


def test_revert_activity_sets_revert_audit_fields():
    activity = _activity(
        is_swapped=True, alternate_name="British Museum", alternate_location="Great Russell St",
        swap_reason="Heavy rain expected", swap_score_trace={"scores": {"rain": 90}, "combined": 90, "adjusted": 90},
        original_lat=51.5073, original_lng=-0.1657, lat=51.5194, lng=-0.1270, type="indoor",
    )
    score_trace = {"scores": {"cold": 20}, "combined": 20, "adjusted": 20}

    asyncio.run(swap_service.revert_activity(AsyncMock(), activity, "rain conditions improved", score_trace))

    assert activity.is_swapped is False
    assert activity.is_reverted is True
    assert activity.reverted_at is not None
    assert activity.revert_reason == "rain conditions improved"
    assert activity.revert_score == score_trace
    assert (activity.lat, activity.lng) == (51.5073, -0.1657)
    assert activity.type == "outdoor"


def test_personalised_replacement_and_reversion(monkeypatch):
    from schemas.personalisation import Preferences

    claude = _mock_claude(monkeypatch, alternate={
        "name": "Gallery", "location": "High St", "lat": 51.5, "lng": -0.1,
        "type": "indoor", "categories": ["art_museums", "art_museums"],
    })
    activity = _activity(original_categories=["nature_parks"])
    alternate = asyncio.run(swap_service.find_alternative_activity(
        activity, _trip(), "Heavy rain", exclude_names=["Museum"],
        preferences=Preferences(interests=["art_museums"], environment_preference="outdoor"),
    ))
    request = claude.messages.create.call_args.kwargs
    prompt = request["messages"][0]["content"]
    assert "art galleries and museums" in prompt and "favor outdoor" in prompt
    assert "Heavy rain" in prompt and "Museum" in prompt
    assert "Choose indoor if the problem is weather generally" in request["system"]
    db = _db()
    asyncio.run(swap_service.suggest_swap(db, activity, alternate, "Heavy rain"))
    assert activity.alternate_categories == ["art_museums"]
    asyncio.run(swap_service.accept_swap(db, activity))
    assert activity.original_categories == ["nature_parks"]
    assert activity.alternate_categories == ["art_museums"]
    asyncio.run(swap_service.revert_activity(AsyncMock(), activity))
    assert activity.original_categories == ["nature_parks"]
    assert activity.alternate_categories is None

def _db():
    db = MagicMock()
    db.commit = AsyncMock()
    # An empty query result (no history rows), like a real session would give.
    db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None)))
    return db


def test_suggest_swap_counts_attempts_and_stages_a_history_row_when_given_a_trip():
    activity = _activity(id=7, day_date=__import__("datetime").date(2026, 8, 1))
    trip = _trip(id=3, user_id=9, destination="London")
    db = _db()

    asyncio.run(swap_service.suggest_swap(
        db, activity, _INDOOR_ALTERNATE, "Heavy rain expected",
        {"scores": {"rain": 90}, "adjusted": 90.0}, trip=trip, source="auto", rule_id="rain",
    ))

    assert activity.swap_attempts == 1
    row = db.add.call_args.args[0]
    assert (row.user_id, row.trip_id, row.activity_id) == (9, 3, 7)
    assert (row.attempt_number, row.source, row.outcome) == (1, "auto", "pending")
    assert (row.alternate_name, row.alternate_location, row.alternate_type) == (
        "British Museum", "Great Russell St", "indoor",
    )
    assert (row.original_name, row.rule_id, row.score) == ("Hyde Park Walk", "rain", 90.0)
    assert row.model == swap_service.MODEL
    # Place only — no coordinates in the history table.
    assert not hasattr(row, "lat") and not hasattr(row, "alternate_lat")


def test_suggest_swap_increments_attempts_for_a_user_requested_another():
    activity = _suggested()  # attempt 1
    trip = _trip()
    db = _db()

    asyncio.run(swap_service.suggest_swap(
        db, activity, {**_INDOOR_ALTERNATE, "name": "Science Museum"}, "Heavy rain expected",
        trip=trip, source="user",
    ))

    assert activity.swap_attempts == 2
    assert db.add.call_args.args[0].attempt_number == 2
    assert db.add.call_args.args[0].source == "user"


def test_suggest_swap_without_a_trip_writes_no_history():
    db = _db()
    asyncio.run(swap_service.suggest_swap(db, _activity(), _INDOOR_ALTERNATE, "Heavy rain expected"))
    db.add.assert_not_called()


def test_clear_suggestion_also_resets_the_attempt_counter():
    activity = _suggested()
    assert activity.swap_attempts == 1

    swap_service.clear_suggestion(activity)

    assert activity.swap_attempts == 0


def test_max_swap_attempts_is_three():
    assert swap_service.MAX_SWAP_ATTEMPTS == 3


def test_reopen_swap_puts_a_rejected_suggestion_back_to_pending():
    activity = _suggested()
    asyncio.run(swap_service.reject_swap(_db(), activity))
    assert activity.swap_status == "rejected"

    asyncio.run(swap_service.reopen_swap(_db(), activity))

    assert activity.swap_status == "pending"
    assert activity.swap_resolved_at is None
    assert activity.alternate_name == "British Museum"


# --- real places (Google) in the swap request -------------------------------

import pytest

from services import swap_places
from services.places_service import Place


def _real_place(pid, name):
    return Place(place_id=pid, name=name, address=f"{name}, London", lat=51.52, lng=-0.13, types=("museum",),
                 periods=None)


def _listed(monkeypatch, places):
    async def fake(activity, trip, exclude_names=(), declined_names=()):
        return places
    monkeypatch.setattr(swap_places, "fetch_swap_candidates", fake)


def _claude_replies(monkeypatch, *picks):
    replies = [MagicMock(content=[MagicMock(type="text", text=json.dumps(p))]) for p in picks]
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=replies)
    monkeypatch.setattr("services.swap_service.settings.anthropic_api_key", "fake-key")
    monkeypatch.setattr("services.swap_service.anthropic.AsyncAnthropic", lambda **kw: client)
    return client


def _pick(pid, name="Claude's name"):
    return {"name": name, "location": "Claude's address", "lat": 1.0, "lng": 2.0, "type": "indoor",
            "categories": [], "place_id": pid}


def test_a_listed_pick_comes_back_with_the_real_place_details(monkeypatch):
    _listed(monkeypatch, [_real_place("g1", "British Museum")])
    client = _claude_replies(monkeypatch, _pick("g1"))

    result = asyncio.run(swap_service.find_alternative_activity(_activity(), _trip(), "Heavy rain expected"))

    assert (result["name"], result["location"], result["lat"], result["lng"], result["place_id"], result["type"]) == \
        ("British Museum", "British Museum, London", 51.52, -0.13, "g1", "indoor")
    assert client.messages.create.await_count == 1


def test_the_request_lists_the_places_and_keeps_the_original_prompt_first(monkeypatch):
    _listed(monkeypatch, [_real_place("g1", "British Museum")])
    client = _claude_replies(monkeypatch, _pick("g1"))

    asyncio.run(swap_service.find_alternative_activity(
        _activity(), _trip(), "Heavy rain expected", exclude_names=["Tower of London"], declined_names=["Tate Modern"],
    ))

    kwargs = client.messages.create.call_args.kwargs
    prompt, system = kwargs["messages"][0]["content"], kwargs["system"]
    assert prompt.startswith('The activity "Hyde Park Walk" at "Hyde Park" (time slot 10:00 - 12:00) is affected by this')
    assert "Do not suggest any of those" in prompt and "declined: Tate Modern" in prompt
    assert "g1 | British Museum | British Museum, London | museum | hours unknown" in prompt
    assert system.startswith("You suggest activity alternatives for London") and "set place_id to its id" in system
    assert swap_service.DECLINED_GUIDANCE in system
    assert "place_id" in kwargs["output_config"]["format"]["schema"]["required"]


def test_an_unlisted_pick_is_asked_again_once_and_the_second_answer_is_used(monkeypatch):
    _listed(monkeypatch, [_real_place("g1", "British Museum")])
    client = _claude_replies(monkeypatch, _pick("made-up"), _pick("g1"))

    result = asyncio.run(swap_service.find_alternative_activity(_activity(), _trip(), "Heavy rain expected"))

    assert result["place_id"] == "g1" and client.messages.create.await_count == 2


def test_two_unlisted_picks_in_a_row_fail_the_request(monkeypatch):
    _listed(monkeypatch, [_real_place("g1", "British Museum")])
    client = _claude_replies(monkeypatch, _pick("made-up"), _pick(""))

    with pytest.raises(ValueError):
        asyncio.run(swap_service.find_alternative_activity(_activity(), _trip(), "Heavy rain expected"))
    assert client.messages.create.await_count == swap_service.MAX_PICK_ATTEMPTS == 2


def test_without_a_shortlist_the_request_is_exactly_as_before(monkeypatch):
    _listed(monkeypatch, [])
    client = _claude_replies(monkeypatch, {"name": "British Museum", "location": "Great Russell St", "lat": 51.5194,
                                           "lng": -0.127, "type": "indoor", "categories": []})

    result = asyncio.run(swap_service.find_alternative_activity(_activity(), _trip(), "Heavy rain expected"))

    kwargs = client.messages.create.call_args.kwargs
    assert "Real places" not in kwargs["messages"][0]["content"] and "place_id" not in kwargs["system"]
    assert "place_id" not in kwargs["output_config"]["format"]["schema"]["properties"]
    assert result["name"] == "British Museum" and "place_id" not in result
    assert client.messages.create.await_count == 1


def test_suggest_swap_keeps_the_alternates_place_id_and_clearing_it_resets_it():
    activity = _activity()
    alternate = {"name": "British Museum", "location": "x", "lat": 51.5, "lng": -0.12, "type": "indoor",
                 "categories": [], "place_id": "g1"}
    asyncio.run(swap_service.suggest_swap(_FakeDb(), activity, alternate, "Heavy rain"))
    assert activity.alternate_place_id == "g1"
    swap_service.clear_suggestion(activity)
    assert activity.alternate_place_id == ""


def test_a_suggestion_without_a_place_id_stores_an_empty_one():
    activity = _activity()
    asyncio.run(swap_service.suggest_swap(_FakeDb(), activity, {"name": "X", "location": "y", "lat": 1.0, "lng": 2.0,
                                                               "type": "indoor", "categories": []}, "Heavy rain"))
    assert activity.alternate_place_id == ""


def test_reverting_clears_the_alternates_place_id():
    activity = _activity(alternate_place_id="g1", is_swapped=True)
    asyncio.run(swap_service.revert_activity(_FakeDb(), activity, "weather cleared"))
    assert activity.alternate_place_id == ""


class _FakeDb:
    def add(self, *a, **k):
        pass

    async def commit(self):
        pass

    async def get(self, *a, **k):
        return None  # revert looks the trip up to recheck the original; none here, and Google is off

    async def execute(self, *a, **k):
        raise AssertionError("no query expected")
