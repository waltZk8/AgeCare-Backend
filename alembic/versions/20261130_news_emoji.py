"""Optional topic emoji for published and curated news."""
from alembic import op
import sqlalchemy as sa

revision = "news_emoji_20261130"
down_revision = "password_reset_20261129"


def upgrade():
    op.add_column("news_items", sa.Column("emoji", sa.String(16), nullable=True))


def downgrade():
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        op.execute("LOCK TABLE news_items IN ACCESS EXCLUSIVE MODE")
        op.execute("""
            DO $$ BEGIN
                IF EXISTS (SELECT 1 FROM news_items WHERE emoji IS NOT NULL) THEN
                    RAISE EXCEPTION 'Downgrade would discard news emoji data';
                END IF;
            END $$;
        """)
    elif connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM news_items WHERE emoji IS NOT NULL)")):
        raise RuntimeError("Downgrade would discard news emoji data")
    op.drop_column("news_items", "emoji")
