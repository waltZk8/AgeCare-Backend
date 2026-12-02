"""Help receiver preferences, device capabilities and attendance."""
import sqlalchemy as sa
from alembic import op

revision = "help_response_20261203"
down_revision = "reminder_sync_20261202"


def upgrade():
    op.add_column("patient_members", sa.Column("help_enabled", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("device_tokens", sa.Column("help_ring", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("help_alerts", sa.Column("attended_by", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_help_attendant", "help_alerts", "users", ["attended_by"], ["id"], ondelete="SET NULL")
    op.add_column("help_alerts", sa.Column("attended_at", sa.DateTime(timezone=True)))
    op.add_column("help_alerts", sa.Column("cancelled_at", sa.DateTime(timezone=True)))
    op.add_column("help_alerts", sa.Column("sent_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE help_alerts SET sent_at = created_at WHERE devices_accepted > 0")


def downgrade():
    op.drop_column("help_alerts", "sent_at")
    op.drop_column("help_alerts", "cancelled_at")
    op.drop_column("help_alerts", "attended_at")
    op.drop_constraint("fk_help_attendant", "help_alerts", type_="foreignkey")
    op.drop_column("help_alerts", "attended_by")
    op.drop_column("device_tokens", "help_ring")
    op.drop_column("patient_members", "help_enabled")
