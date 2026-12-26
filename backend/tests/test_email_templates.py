from services import email_templates


def test_test_email_returns_html_and_text():
    html, text = email_templates.test_email()
    assert "Navia" in html
    assert "<html>" in html.lower()
    assert "notifications are working" in text
    assert "<" not in text  # plain-text part has no markup


def _swap(**overrides):
    defaults = dict(
        trip_name="Paris Trip", reason="Heavy rain expected (80.0% chance)",
        day_date="2026-08-01", original_name="Louvre Courtyard Walk", original_location="Louvre, Paris",
        alternate_name="Musée d'Orsay", alternate_location="1 Rue de la Légion d'Honneur, Paris",
    )
    defaults.update(overrides)
    return defaults


def test_swap_digest_email_lists_each_swap():
    swaps = [
        _swap(trip_name="Paris Trip", reason="Heavy rain expected (80.0% chance)"),
        _swap(trip_name="London Trip", reason="Heavy rain expected (65.0% chance)"),
    ]
    html, text = email_templates.swap_digest_email(swaps)

    assert html.count("Paris Trip") == 1
    assert html.count("London Trip") == 1
    assert "80.0%" in html and "65.0%" in html
    assert "Paris Trip" in text and "London Trip" in text


def test_swap_digest_email_escapes_html_special_characters():
    swaps = [_swap(trip_name="Mom & Dad's <Trip>", original_name="Tate & Modern")]
    html, text = email_templates.swap_digest_email(swaps)

    assert "<Trip>" not in html
    assert "Mom &amp; Dad's &lt;Trip&gt;" in html
    assert "Tate &amp; Modern" in html
    # plain-text part is never HTML-escaped
    assert "Mom & Dad's <Trip>" in text


def test_swap_digest_email_shows_day_and_before_after():
    html, text = email_templates.swap_digest_email([_swap()])

    assert "Sat, 01 Aug" in html
    for body in (html, text):
        assert "Louvre Courtyard Walk" in body
        assert "Louvre, Paris" in body
        assert "Musée d'Orsay" in body
        assert "1 Rue de la Légion d'Honneur, Paris" in body


def test_swap_digest_email_uses_the_matching_rule_icon_not_always_rain():
    # Regression test: every swap row used to show the rain umbrella
    # regardless of which rule actually triggered it (e.g. a wind-triggered
    # swap showing ☔ instead of 💨) — rule_id now selects the icon.
    swaps = [
        _swap(rule_id="wind", reason="Strong winds expected — unsafe/unpleasant for this activity"),
        _swap(rule_id="extreme_heat", reason="Extreme heat expected (around 38.0°C) — unsafe for extended outdoor exertion"),
        _swap(rule_id="beach_safety", reason="Poor beach safety conditions expected"),
    ]
    html, text = email_templates.swap_digest_email(swaps)

    assert "💨 Strong winds" in html
    assert "🔥 Extreme heat" in html
    assert "🏖️ Poor beach safety" in html
    assert "☔ Strong winds" not in html
    assert "☔ Extreme heat" not in html
    assert "☔ Poor beach safety" not in html


def test_swap_digest_email_falls_back_to_rain_icon_when_rule_id_missing():
    # Backward compatibility: any caller not yet passing rule_id (or a
    # future unmapped rule) still gets the original rain icon, not a
    # missing/blank one.
    html, text = email_templates.swap_digest_email([_swap()])
    assert "☔ Heavy rain expected" in html


def test_swap_digest_email_presents_swaps_as_suggestions_not_done_deals():
    html, text = email_templates.swap_digest_email([_swap()])

    assert "SUGGESTED" in html
    assert "REBOOKED" not in html
    assert "suggested" in html.lower()
    assert "accept or reject" in html.lower()
    assert "accept or reject" in text.lower()
    assert "automatically updated" not in text
    # The original is still the plan until the user accepts, so it isn't struck through.
    assert "line-through" not in html


def test_swap_digest_email_heading_and_tag_reflect_a_suggestion():
    html, _ = email_templates.swap_digest_email([_swap()])

    assert "suggested for your trip" in html.lower()
    assert "SUGGESTED CHANGE" in html


def test_reverted_only_digest_keeps_the_updated_heading():
    reverted = [{
        "trip_name": "Paris Trip", "day_date": "2026-08-01",
        "restored_name": "Louvre Courtyard Walk", "restored_location": "Louvre, Paris",
        "previous_alternate_name": "Musée d'Orsay", "previous_alternate_location": "Paris",
    }]
    html, _ = email_templates.swap_digest_email([], None, reverted)

    assert "updated for weather" in html.lower()
    assert "SUGGESTED CHANGE" not in html
