"""Store explicit user and trip preferences and optional activity categories."""

from alembic import op
import sqlalchemy as sa

revision = "6b92ec473dfa"
down_revision = "5f89fbd41ecf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_preferences",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("interests", sa.JSON(), nullable=False),
        sa.Column("environment_preference", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("environment_preference IN ('indoor', 'balanced', 'outdoor')",
                           name="ck_user_preferences_environment"),
    )
    op.add_column("trips", sa.Column("preferences", sa.JSON(), nullable=True))
    for column in ("original_categories", "alternate_categories"):
        op.add_column("activities", sa.Column(column, sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("activities", "alternate_categories")
    op.drop_column("activities", "original_categories")
    op.drop_column("trips", "preferences")
    op.drop_table("user_preferences")
