from datetime import date, datetime
from typing import Any
from sqlalchemy import JSON, String, Date, DateTime, Boolean, Float, ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column
from models.base import Base

class Activity(Base):
    __tablename__ = "activities"

    id: Mapped[int] = mapped_column(primary_key=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), nullable=False)
    day_date: Mapped[date] = mapped_column(Date, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    type: Mapped[str] = mapped_column(String(10), nullable=False)  # "indoor" | "outdoor"
    time_slot: Mapped[str] = mapped_column(String(50), nullable=False)
    location: Mapped[str] = mapped_column(String(255), default="", server_default="")
    description: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    lat: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    lng: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    is_swapped: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    alternate_name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    alternate_location: Mapped[str] = mapped_column(String(255), default="", server_default="")
    swap_reason: Mapped[str] = mapped_column(String(255), default="", server_default="")

    # The per-metric scores (see services/weather_rules.py's
    # score_activity()) that triggered this swap — e.g.
    # {"scores": {"cold": 80, "wind": 50}, "combined": 100, "adjusted": 90}.
    # None for a rain-caused swap (rain isn't part of the scoring engine,
    # see auto_swap_service.py) or for an activity never swapped.
    swap_score_trace: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    # Pre-swap lat/lng, stashed by swap_service.accept_swap() before it moves
    # lat/lng to the alternate's coordinates (which have no other backup —
    # unlike name/location, which accept_swap never touches). None for an
    # activity never swapped; cleared back to None on revert.
    original_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    original_lng: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Comma-separated subset of {"view_dependent", "wind_exposed",
    # "strenuous_outdoor", "beach"} — tagged by Claude at generation time,
    # read by services/weather_rules.py's targeted rules to decide which
    # activities a given weather condition actually affects. Empty string
    # (not one of the tags) means "not specifically weather-sensitive".
    weather_sensitivity: Mapped[str] = mapped_column(String(255), default="", server_default="")

    # User-set: marks this activity as already booked/committed (e.g. a
    # timed museum ticket) — excluded from weather auto-swap entirely, and
    # preserved (not deleted) across a full itinerary regeneration. See
    # services/itinerary_service.py generate_itinerary() and
    # services/auto_swap_service.py run_auto_swap().
    is_fixed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    # Revert-side counterparts to is_swapped/swap_reason/swap_score_trace
    # above — track only the most recent swap/revert cycle (same
    # latest-event-overwrites model already used for the swap fields, not a
    # full history). is_reverted distinguishes "never touched" from "was
    # swapped then reverted", since is_swapped=False alone can't tell those
    # apart. Set by services/swap_service.py's accept_swap()/revert_activity().
    swapped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_reverted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    revert_reason: Mapped[str] = mapped_column(String(255), default="", server_default="")
    revert_score: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    original_categories: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    alternate_categories: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))

    # The user's outcome on a weather-swap suggestion. "" = never suggested,
    # "pending" = Claude proposed an alternate (alternate_* filled in, but
    # is_swapped stays False and lat/lng/type are untouched until the user
    # accepts), "accepted" = applied to the itinerary (is_swapped=True),
    # "rejected" = the user kept the original. See services/swap_service.py's
    # suggest_swap()/accept_swap()/reject_swap(). Rows swapped automatically
    # before this existed stay "" with is_swapped=True (legacy).
    swap_status: Mapped[str] = mapped_column(String(10), default="", server_default="")
    swap_resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # The pending alternate's map pin/type, held until accept_swap() moves
    # lat/lng/type onto them — alternate_name/alternate_location above only
    # carry the text. None/"" unless a suggestion is pending or was resolved.
    alternate_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    alternate_lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    alternate_type: Mapped[str] = mapped_column(String(10), default="", server_default="")
    # The Google place behind the pending/chosen alternate ("" when it came from Claude alone).
    # Alternates are filtered to places open at this activity's slot before Claude sees them,
    # so there is no status to keep: the card shows nothing for a confirmed place.
    alternate_place_id: Mapped[str] = mapped_column(String(255), default="", server_default="")

    # How many suggestions Claude has made for this activity in the current
    # cycle (1 = the weather check's own, 2.. = "Suggest another"); caps the
    # user-triggered ones at swap_service.MAX_SWAP_ATTEMPTS. Reset to 0 when a
    # suggestion is cleared. The full per-attempt record is in swap_suggestions.
    swap_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # Google Places check result (services/activity_validation.py). place_id is
    # the Google place this activity was matched to ("" = never matched, e.g. a
    # place the user typed that we haven't looked up). validation_status is one
    # of the status constants in activity_validation ("" = not checked), with a
    # short human note such as "Closed on Mondays". Only the id is meant to be
    # kept long-term; status and note are re-derived whenever the activity is
    # re-checked, because Google's terms restrict how long its content may be cached.
    place_id: Mapped[str] = mapped_column(String(255), default="", server_default="")
    validation_status: Mapped[str] = mapped_column(String(24), default="", server_default="")
    validation_note: Mapped[str] = mapped_column(String(255), default="", server_default="")
    validated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
