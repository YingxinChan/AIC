from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base


class SwapSuggestion(Base):
    """One row per Claude swap attempt — an append-only history kept for
    analysing which suggestions people actually take (acceptance rate by
    weather rule, indoor vs outdoor alternatives, how often users ask for
    another, ...). The live state a card renders still lives on `activities`
    (swap_status/alternate_*), which only ever holds the latest attempt.

    Place only, no coordinates: lat/lng stay on the activity row because
    accept needs them, but they add nothing to analysis.

    trip_id/activity_id are SET NULL rather than CASCADE so the history
    outlives a regenerated itinerary or a deleted trip; the original_*/
    destination/day_date/time_slot columns snapshot what was planned for the
    same reason. user_id cascades, so deleting an account deletes its history.
    """
    __tablename__ = "swap_suggestions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    trip_id: Mapped[int | None] = mapped_column(ForeignKey("trips.id", ondelete="SET NULL"), nullable=True)
    activity_id: Mapped[int | None] = mapped_column(
        ForeignKey("activities.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # What was planned when this was suggested.
    destination: Mapped[str] = mapped_column(String(255), default="", server_default="")
    day_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    time_slot: Mapped[str] = mapped_column(String(50), default="", server_default="")
    original_name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    original_location: Mapped[str] = mapped_column(String(255), default="", server_default="")
    original_type: Mapped[str] = mapped_column(String(10), default="", server_default="")

    # What Claude suggested.
    alternate_name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    alternate_location: Mapped[str] = mapped_column(String(255), default="", server_default="")
    alternate_type: Mapped[str] = mapped_column(String(10), default="", server_default="")

    # Why, and how.
    reason: Mapped[str] = mapped_column(String(255), default="", server_default="")
    rule_id: Mapped[str] = mapped_column(String(30), default="", server_default="")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)  # the combined "adjusted" weather score
    model: Mapped[str] = mapped_column(String(50), default="", server_default="")
    # 1 for the weather check's own suggestion, 2..MAX for each "Suggest
    # another". Counted per suggestion cycle (it restarts once a suggestion is
    # withdrawn or the activity is edited), matching activities.swap_attempts.
    attempt_number: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    source: Mapped[str] = mapped_column(String(10), default="auto", server_default="auto")  # "auto" | "user"

    # "pending" | "accepted" | "rejected" | "replaced" (user asked for another)
    # | "withdrawn" (weather cleared) | "discarded" (activity edited/deleted,
    # itinerary regenerated, trip deleted).
    outcome: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    # How many times the user brought a rejected suggestion back ("Suggest again").
    reopened_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    suggested_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
