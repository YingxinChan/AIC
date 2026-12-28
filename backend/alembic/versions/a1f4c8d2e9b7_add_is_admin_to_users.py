"""add is_admin to users

Revision ID: a1f4c8d2e9b7
Revises: e4b7d1a9c630
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a1f4c8d2e9b7"
down_revision: Union[str, Sequence[str], None] = "e4b7d1a9c630"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("is_admin", sa.Boolean(), server_default="false", nullable=False))


def downgrade() -> None:
    op.drop_column("users", "is_admin")
