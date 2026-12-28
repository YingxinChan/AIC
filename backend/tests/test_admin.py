import asyncio
import uuid

import pytest
from fastapi import HTTPException

from core.security import require_admin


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
