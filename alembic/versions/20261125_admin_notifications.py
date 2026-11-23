"""Record console deliveries and ticket resolution atomically."""
from alembic import op
import sqlalchemy as sa

revision = "admin_notifications_20261125"
down_revision = "elder_device_pairing_20261124"


def upgrade():
    op.add_column("support_tickets", sa.Column("ticket_number", sa.BigInteger()))
    op.add_column("support_tickets", sa.Column("csat_survey_id", sa.Uuid()))
    op.add_column("support_tickets", sa.Column("resolved_at", sa.DateTime(timezone=True)))
    op.create_table(
        "admin_notification_receipts",
        sa.Column("idempotency_key", sa.String(255), primary_key=True),
    )


def downgrade():
    op.execute("LOCK TABLE admin_notification_receipts, support_tickets IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM admin_notification_receipts)
                OR EXISTS (SELECT 1 FROM support_tickets WHERE ticket_number IS NOT NULL
                           OR csat_survey_id IS NOT NULL OR resolved_at IS NOT NULL) THEN
                RAISE EXCEPTION 'Downgrade would discard console notification data';
            END IF;
        END $$;
    """)
    op.drop_table("admin_notification_receipts")
    for column in ("resolved_at", "csat_survey_id", "ticket_number"):
        op.drop_column("support_tickets", column)
