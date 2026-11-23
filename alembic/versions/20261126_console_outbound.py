"""Enable outbound support metadata and private user replies."""
from alembic import op
import sqlalchemy as sa

revision = "console_outbound_20261126"
down_revision = "admin_notifications_20261125"


def upgrade():
    op.add_column("support_tickets", sa.Column("priority", sa.String(10), nullable=False, server_default="medium"))
    op.add_column("support_tickets", sa.Column("plan", sa.String(10)))
    op.create_check_constraint("ck_ticket_priority", "support_tickets",
                               "priority IN ('low','medium','high','critical')")
    op.create_check_constraint("ck_ticket_plan", "support_tickets", "plan IN ('free','gold','platinum','provider')")
    op.create_table("support_user_replies",
                    sa.Column("id", sa.Uuid(), primary_key=True),
                    sa.Column("ticket_id", sa.Uuid(), sa.ForeignKey("support_tickets.id", ondelete="CASCADE"),
                              nullable=False, index=True),
                    sa.Column("body", sa.Text(), nullable=False),
                    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def downgrade():
    op.execute("LOCK TABLE support_tickets, support_user_replies IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM support_user_replies)
               OR EXISTS (SELECT 1 FROM support_tickets WHERE priority <> 'medium' OR plan IS NOT NULL) THEN
                RAISE EXCEPTION 'Downgrade would discard outbound support data';
            END IF;
        END $$;
    """)
    op.drop_table("support_user_replies")
    op.drop_constraint("ck_ticket_plan", "support_tickets", type_="check")
    op.drop_constraint("ck_ticket_priority", "support_tickets", type_="check")
    op.drop_column("support_tickets", "plan")
    op.drop_column("support_tickets", "priority")
