"""add_swap_status_to_activities

Revision ID: a7c3e91d2b46
Revises: 5f89fbd41ecf
Create Date: 2026-12-26 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7c3e91d2b46'
down_revision: Union[str, Sequence[str], None] = '5f89fbd41ecf'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('activities', sa.Column('swap_status', sa.String(length=10), server_default='', nullable=False))
    op.add_column('activities', sa.Column('swap_resolved_at', sa.DateTime(), nullable=True))
    op.add_column('activities', sa.Column('alternate_lat', sa.Float(), nullable=True))
    op.add_column('activities', sa.Column('alternate_lng', sa.Float(), nullable=True))
    op.add_column('activities', sa.Column('alternate_type', sa.String(length=10), server_default='', nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('activities', 'alternate_type')
    op.drop_column('activities', 'alternate_lng')
    op.drop_column('activities', 'alternate_lat')
    op.drop_column('activities', 'swap_resolved_at')
    op.drop_column('activities', 'swap_status')
