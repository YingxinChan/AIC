"""add_alternate_place_id_to_activities

Revision ID: e4b7d1a9c630
Revises: d3a9c4e7b152
Create Date: 2026-12-28 17:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e4b7d1a9c630'
down_revision: Union[str, Sequence[str], None] = 'd3a9c4e7b152'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('activities', sa.Column('alternate_place_id', sa.String(length=255), server_default='', nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('activities', 'alternate_place_id')
