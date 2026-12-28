import asyncio
import uuid
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.pool import NullPool
from main import app
from core.database import get_db
from core.config import settings
from models.user import User
from models.trip import Trip
from models.swap_suggestion import SwapSuggestion


@pytest.fixture(autouse=True)
def _never_call_real_google(monkeypatch):
    """backend/.env holds a real Google key, and every test shares it. Without this, any
    test that generates an itinerary would make live (billable) Places requests. Tests that
    want Google behaviour fake the places_service functions themselves."""
    monkeypatch.setattr(settings, "google_places_api_key", "")


# NullPool + statement_cache_size=0 is required for Supabase (pgbouncer in
# transaction mode). NullPool prevents asyncpg "operation in progress" errors
# when TestClient makes multiple sequential requests in one test function.
# statement_cache_size=0 prevents DuplicatePreparedStatementError from
# pgbouncer reusing connections that already have named prepared statements.
_test_engine = create_async_engine(
    settings.database_url,
    poolclass=NullPool,
    connect_args={"statement_cache_size": 0},
)
_TestSessionLocal = async_sessionmaker(_test_engine, expire_on_commit=False)


async def _override_get_db():
    async with _TestSessionLocal() as session:
        yield session


app.dependency_overrides[get_db] = _override_get_db


@pytest.fixture
def client():
    return TestClient(app)


def _new_auth_client():
    c = TestClient(app)
    email = f"test+{uuid.uuid4()}@example.com"
    response = c.post("/api/auth/register", json={"email": email, "password": "testpass123"})
    token = response.json()["token"]
    c.headers["Authorization"] = f"Bearer {token}"
    return c


@pytest.fixture
def auth_client():
    return _new_auth_client()


@pytest.fixture
def other_auth_client():
    """A second, independently-registered user — for asserting that one
    user's trips/activities are invisible/unmodifiable to another user."""
    return _new_auth_client()


def history_rows(activity_id=None, row_id=None):
    """swap_suggestions rows for an activity (oldest first), or one row by id —
    by id still works after the activity/trip is deleted (activity_id is then
    NULL, which is the point of SET NULL)."""
    async def _inner():
        async with _TestSessionLocal() as db:
            query = select(SwapSuggestion).order_by(SwapSuggestion.attempt_number, SwapSuggestion.id)
            if row_id is not None:
                query = query.where(SwapSuggestion.id == row_id)
            else:
                query = query.where(SwapSuggestion.activity_id == activity_id)
            return (await db.execute(query)).scalars().all()
    return asyncio.run(_inner())


def pytest_sessionfinish(session, exitstatus):
    """Tests run against the real shared Supabase DB (see engine setup above),
    so every user/trip/activity they create is a permanent row unless we clean
    it up. All test-created users follow the `test+<uuid>@example.com` pattern
    (see this file and test_auth.py) — delete them and their trips (activities
    cascade automatically) once the whole run finishes."""

    async def cleanup():
        async with _TestSessionLocal() as db:
            result = await db.execute(
                select(User.id).where(User.email.like("test+%@example.com"))
            )
            user_ids = [uid for (uid,) in result]
            if not user_ids:
                return
            await db.execute(delete(Trip).where(Trip.user_id.in_(user_ids)))
            await db.execute(delete(User).where(User.id.in_(user_ids)))
            await db.commit()

    asyncio.run(cleanup())


@pytest.fixture
def invalidate_trip_override():
    """Simulate persisted data from an older taxonomy, bypassing API write validation."""
    async def store(trip_id):
        async with _TestSessionLocal() as db:
            trip = await db.get(Trip, trip_id)
            trip.preferences = {"interests": ["retired_category"]}
            await db.commit()

    return lambda trip_id: asyncio.run(store(trip_id))
