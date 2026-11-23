"""Categorize existing tickets and capture local moderation requests."""
from alembic import op
import sqlalchemy as sa

revision = "support_moderation_20261123"
down_revision = "elder_pairing_20261122"


def upgrade():
    op.add_column("support_tickets", sa.Column("category", sa.String(32), nullable=False, server_default="other"))
    op.create_check_constraint("ck_support_category", "support_tickets",
        "category IN ('account_access','wearable_sync','alerts_push','billing_plans','medications','other')")
    op.create_table(
        "content_reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("reporter_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("content_type", sa.String(32), nullable=False),
        sa.Column("content_ref", sa.String(64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("content_type IN ('caregiver_profile','message','photo','news')", name="ck_report_content_type"),
    )


def downgrade():
    op.execute("LOCK TABLE support_tickets, content_reports IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM content_reports)
               OR EXISTS (SELECT 1 FROM support_tickets WHERE category <> 'other') THEN
                RAISE EXCEPTION 'Downgrade would discard reports or ticket categories';
            END IF;
        END $$;
    """)
    op.drop_table("content_reports")
    op.drop_constraint("ck_support_category", "support_tickets", type_="check")
    op.drop_column("support_tickets", "category")
