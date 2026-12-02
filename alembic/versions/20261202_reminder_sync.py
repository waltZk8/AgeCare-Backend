"""Scoped reminder synchronization and opt-in data messages."""
import sqlalchemy as sa
from alembic import op

revision = "reminder_sync_20261202"
down_revision = "console_contract_20261201"


def upgrade():
    op.add_column("device_tokens", sa.Column("agenda_sync", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.create_table(
        "reminder_sync_credentials",
        sa.Column("family_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("read_after", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_reminder_sync_credentials_user_id", "reminder_sync_credentials", ["user_id"])


def downgrade():
    op.drop_index("ix_reminder_sync_credentials_user_id", table_name="reminder_sync_credentials")
    op.drop_table("reminder_sync_credentials")
    op.drop_column("device_tokens", "agenda_sync")
