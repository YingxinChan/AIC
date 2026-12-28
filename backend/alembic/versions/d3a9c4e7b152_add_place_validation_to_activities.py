"""add_place_validation_to_activities

Revision ID: d3a9c4e7b152
Revises: 6b92ec473dfa
Create Date: 2026-12-28 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd3a9c4e7b152'
down_revision: Union[str, Sequence[str], None] = '6b92ec473dfa'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('activities', sa.Column('place_id', sa.String(length=255), server_default='', nullable=False))
    op.add_column('activities', sa.Column('validation_status', sa.String(length=24), server_default='', nullable=False))
    op.add_column('activities', sa.Column('validation_note', sa.String(length=255), server_default='', nullable=False))
    op.add_column('activities', sa.Column('validated_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('activities', 'validated_at')
    op.drop_column('activities', 'validation_note')
    op.drop_column('activities', 'validation_status')
    op.drop_column('activities', 'place_id')
