"""Store minimal usage events for AgeCare."""
from alembic import op
import sqlalchemy as sa

revision = "usage_20261115"
down_revision = "vitals_20261104"


def upgrade():
    op.create_table(
        "feature_usage_events",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("feature", sa.String(40), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("feature_usage_events")
