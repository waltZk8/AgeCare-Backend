"""Optional editorial images for news items."""
from alembic import op
import sqlalchemy as sa

revision = "news_images_20261128"
down_revision = "console_feeds_20261127"


def upgrade():
    op.add_column("news_items", sa.Column("image_url", sa.Text(), nullable=True))
    op.add_column("news_items", sa.Column("image_credit", sa.String(160), nullable=True))


def downgrade():
    op.execute("LOCK TABLE news_items IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM news_items WHERE image_url IS NOT NULL OR image_credit IS NOT NULL) THEN
                RAISE EXCEPTION 'Downgrade would discard news image data';
            END IF;
        END $$;
    """)
    op.drop_column("news_items", "image_credit")
    op.drop_column("news_items", "image_url")
