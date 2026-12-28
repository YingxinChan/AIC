"""Create a new admin account.

    python scripts/make_admin.py admin@example.com

This is the only way to grant admin access. The password is typed here, hidden, so it never
appears in code, shell history or chat.

It only ever creates new accounts. Sign-up does not verify emails, so an existing account
may belong to someone else, and changing its password would not end logins already issued.
"""
import asyncio
import getpass
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import func, select

from core.database import AsyncSessionLocal
from core.security import hash_password
from models.user import User

MIN_PASSWORD_LENGTH = 8


def ask_new_password() -> str:
    password = getpass.getpass(f"New admin password ({MIN_PASSWORD_LENGTH}+ characters): ")
    if len(password) < MIN_PASSWORD_LENGTH:
        sys.exit("Password is too short. Nothing was changed.")
    if password != getpass.getpass("Type it again: "):
        sys.exit("Passwords do not match. Nothing was changed.")
    return password


async def make_admin(email: str) -> None:
    email = email.strip().lower()
    async with AsyncSessionLocal() as db:
        user = (await db.execute(select(User).where(func.lower(User.email) == email))).scalar_one_or_none()
        if user is not None:
            sys.exit(f"{email} already has an account, so nothing was changed. Use a new email for the admin.")
        db.add(User(email=email, hashed_password=hash_password(ask_new_password()), is_admin=True))
        await db.commit()
    print(f"Admin account created for {email}.")


if __name__ == "__main__":
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        sys.exit("Usage: python scripts/make_admin.py <email>")
    asyncio.run(make_admin(sys.argv[1]))
