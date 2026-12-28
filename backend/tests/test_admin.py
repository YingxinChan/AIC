import asyncio
import uuid

import pytest
from fastapi import HTTPException

from core.security import require_admin
from scripts import make_admin
from tests.conftest import _TestSessionLocal


def test_require_admin_lets_an_admin_through():
    user = {"id": 1, "is_admin": True}
    assert asyncio.run(require_admin(user)) is user


def test_require_admin_refuses_a_normal_user():
    with pytest.raises(HTTPException) as error:
        asyncio.run(require_admin({"id": 1, "is_admin": False}))
    assert error.value.status_code == 403


def test_signing_up_never_makes_an_admin(client):
    email = f"test+{uuid.uuid4()}@example.com"
    registered = client.post("/api/auth/register", json={"email": email, "password": "testpass123", "is_admin": True})
    assert registered.json()["user"]["is_admin"] is False

    token = registered.json()["token"]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["user"]["is_admin"] is False


def _run_script(monkeypatch, email, password="adminpass123"):
    monkeypatch.setattr(make_admin, "AsyncSessionLocal", _TestSessionLocal)
    monkeypatch.setattr(make_admin.getpass, "getpass", lambda prompt: password)
    asyncio.run(make_admin.make_admin(email))


def test_the_script_creates_an_admin_who_can_log_in(client, monkeypatch):
    email = f"test+{uuid.uuid4()}@example.com"

    _run_script(monkeypatch, email)

    login = client.post("/api/auth/login", json={"email": email, "password": "adminpass123"})
    assert login.json()["user"]["is_admin"] is True


def test_the_script_refuses_an_account_someone_already_registered(client, monkeypatch):
    email = f"test+{uuid.uuid4()}@example.com"
    token = client.post("/api/auth/register", json={"email": email, "password": "testpass123"}).json()["token"]

    with pytest.raises(SystemExit):
        _run_script(monkeypatch, email.upper())

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["user"]["is_admin"] is False
