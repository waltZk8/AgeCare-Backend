"""Create the local console feed cache."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "console_feeds_20261127"
down_revision = "console_outbound_20261126"


def upgrade():
    op.create_table(
        "console_feed_items",
        sa.Column("feed", sa.Text(), primary_key=True),
        sa.Column("item_id", sa.Text(), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
    )
    op.create_table(
        "console_feed_cursors",
        sa.Column("feed", sa.Text(), primary_key=True),
        sa.Column("since", sa.Text()),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.execute("LOCK TABLE console_feed_items, console_feed_cursors IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM console_feed_items)
               OR EXISTS (SELECT 1 FROM console_feed_cursors) THEN
                RAISE EXCEPTION 'Downgrade would discard synchronized feed data';
            END IF;
        END $$;
    """)
    op.drop_table("console_feed_cursors")
    op.drop_table("console_feed_items")
