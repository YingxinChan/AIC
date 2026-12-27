def test_all_model_tables_registered_in_metadata():
    from models import Base
    table_names = set(Base.metadata.tables.keys())
    assert "users" in table_names
    assert "trips" in table_names
    assert "activities" in table_names


def test_activities_table_has_the_swap_outcome_columns():
    from models import Base
    columns = Base.metadata.tables["activities"].columns
    for name in ("swap_status", "swap_resolved_at", "alternate_lat", "alternate_lng", "alternate_type"):
        assert name in columns
    assert columns["swap_status"].nullable is False
    assert columns["swap_status"].server_default.arg == ""


def test_swap_suggestions_history_table_keeps_places_not_coordinates():
    from models import Base
    table = Base.metadata.tables["swap_suggestions"]
    columns = set(table.columns.keys())
    assert {"user_id", "trip_id", "activity_id", "alternate_name", "alternate_location", "alternate_type",
            "original_name", "reason", "rule_id", "score", "model", "attempt_number", "source",
            "outcome", "reopened_count", "suggested_at", "resolved_at"} <= columns
    assert not {"lat", "lng", "alternate_lat", "alternate_lng"} & columns
    # History must survive a regenerated itinerary / deleted trip, but not a deleted account.
    ondelete = {c.name: [fk.ondelete for fk in c.foreign_keys] for c in table.columns if c.foreign_keys}
    assert ondelete == {"user_id": ["CASCADE"], "trip_id": ["SET NULL"], "activity_id": ["SET NULL"]}


def test_activities_table_has_the_swap_attempts_counter():
    from models import Base
    assert "swap_attempts" in Base.metadata.tables["activities"].columns
