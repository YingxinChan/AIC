"""Append-only record of every Claude swap attempt (see
models/swap_suggestion.py) — kept for analysing which suggestions people take.
The live card state stays on `activities`; nothing here drives behaviour, so a
failure to write history must never be the reason a user's click fails."""
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from models.activity import Activity
from models.swap_suggestion import SwapSuggestion
from models.trip import Trip


def record_suggestion(
    db: AsyncSession,
    activity: Activity,
    trip: Trip,
    alternate: dict,
    reason: str,
    *,
    attempt: int,
    source: str,
    rule_id: str = "",
    score: float | None = None,
    model: str = "",
) -> SwapSuggestion:
    """Stage one history row (the caller's commit persists it, in the same
    transaction as the activity's own suggestion fields)."""
    row = SwapSuggestion(
        user_id=trip.user_id, trip_id=trip.id, activity_id=activity.id,
        destination=trip.destination or "", day_date=activity.day_date, time_slot=activity.time_slot,
        original_name=activity.name, original_location=activity.location, original_type=activity.type,
        alternate_name=alternate["name"], alternate_location=alternate["location"],
        alternate_type=alternate["type"],
        reason=reason, rule_id=rule_id, score=score, model=model,
        attempt_number=attempt, source=source, outcome="pending",
    )
    db.add(row)
    return row


async def resolve_open(db: AsyncSession, activity_id: int | None, outcome: str) -> None:
    """Close the activity's pending history row with `outcome` (no commit)."""
    await db.execute(
        update(SwapSuggestion)
        .where(SwapSuggestion.activity_id == activity_id, SwapSuggestion.outcome == "pending")
        .values(outcome=outcome, resolved_at=datetime.utcnow())
    )


async def reopen_latest_rejected(db: AsyncSession, activity_id: int | None) -> None:
    """A rejected suggestion the user brought back ("Suggest again") — same
    row goes pending again, with reopened_count recording the change of mind.
    Newest by id, not by attempt_number: that number restarts at 1 whenever a
    suggestion cycle is cleared, so an older cycle's row can outrank a newer one."""
    result = await db.execute(
        select(SwapSuggestion)
        .where(SwapSuggestion.activity_id == activity_id, SwapSuggestion.outcome == "rejected")
        .order_by(SwapSuggestion.id.desc())
        .limit(1)
    )
    row = result.scalar_one_or_none()
    if row is not None:
        row.outcome = "pending"
        row.resolved_at = None
        row.reopened_count = (row.reopened_count or 0) + 1


async def latest_row(db: AsyncSession, activity_id: int | None) -> SwapSuggestion | None:
    """Most recent row by id (attempt_number restarts each cycle, see above)."""
    result = await db.execute(
        select(SwapSuggestion)
        .where(SwapSuggestion.activity_id == activity_id)
        .order_by(SwapSuggestion.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def offered_names(db: AsyncSession, activity_id: int) -> list[str]:
    """Every venue ever suggested for this activity, so "Suggest another"
    never repeats one."""
    result = await db.execute(
        select(SwapSuggestion.alternate_name).where(SwapSuggestion.activity_id == activity_id)
    )
    return [name for (name,) in result if name]


async def discard_open_for_trip(db: AsyncSession, trip_id: int, only_unfixed: bool = False) -> None:
    """Close pending history rows for a trip's activities that are about to be
    deleted (a regenerate drops the non-fixed ones; deleting the trip drops
    all) — no commit, the caller's delete/commit follows."""
    ids = select(Activity.id).where(Activity.trip_id == trip_id)
    if only_unfixed:
        ids = ids.where(Activity.is_fixed.is_(False))
    await db.execute(
        update(SwapSuggestion)
        .where(SwapSuggestion.outcome == "pending", SwapSuggestion.activity_id.in_(ids))
        .values(outcome="discarded", resolved_at=datetime.utcnow())
    )
