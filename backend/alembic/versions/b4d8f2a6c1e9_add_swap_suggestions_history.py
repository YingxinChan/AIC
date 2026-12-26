"""add_swap_suggestions_history

Revision ID: b4d8f2a6c1e9
Revises: a7c3e91d2b46
Create Date: 2026-12-26 19:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b4d8f2a6c1e9'
down_revision: Union[str, Sequence[str], None] = 'a7c3e91d2b46'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('activities', sa.Column('swap_attempts', sa.Integer(), server_default='0', nullable=False))
    op.create_table(
        'swap_suggestions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('trip_id', sa.Integer(), nullable=True),
        sa.Column('activity_id', sa.Integer(), nullable=True),
        sa.Column('destination', sa.String(length=255), server_default='', nullable=False),
        sa.Column('day_date', sa.Date(), nullable=True),
        sa.Column('time_slot', sa.String(length=50), server_default='', nullable=False),
        sa.Column('original_name', sa.String(length=255), server_default='', nullable=False),
        sa.Column('original_location', sa.String(length=255), server_default='', nullable=False),
        sa.Column('original_type', sa.String(length=10), server_default='', nullable=False),
        sa.Column('alternate_name', sa.String(length=255), server_default='', nullable=False),
        sa.Column('alternate_location', sa.String(length=255), server_default='', nullable=False),
        sa.Column('alternate_type', sa.String(length=10), server_default='', nullable=False),
        sa.Column('reason', sa.String(length=255), server_default='', nullable=False),
        sa.Column('rule_id', sa.String(length=30), server_default='', nullable=False),
        sa.Column('score', sa.Float(), nullable=True),
        sa.Column('model', sa.String(length=50), server_default='', nullable=False),
        sa.Column('attempt_number', sa.Integer(), server_default='1', nullable=False),
        sa.Column('source', sa.String(length=10), server_default='auto', nullable=False),
        sa.Column('outcome', sa.String(length=12), server_default='pending', nullable=False),
        sa.Column('reopened_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('suggested_at', sa.DateTime(), nullable=False),
        sa.Column('resolved_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['activity_id'], ['activities.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_swap_suggestions_user_id', 'swap_suggestions', ['user_id'])
    op.create_index('ix_swap_suggestions_activity_id', 'swap_suggestions', ['activity_id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_swap_suggestions_activity_id', table_name='swap_suggestions')
    op.drop_index('ix_swap_suggestions_user_id', table_name='swap_suggestions')
    op.drop_table('swap_suggestions')
    op.drop_column('activities', 'swap_attempts')
