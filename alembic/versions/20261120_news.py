"""Manual news curation; no ingestion provider or network access."""
from alembic import op

revision = "news_20261120"
down_revision = "support_notices_20261116"


def upgrade():
    # Re-running this revision's DDL is safe after a partially completed setup.
    # The application stores source_url in canonical form before insertion.
    op.execute("""
        CREATE TABLE IF NOT EXISTS news_items (
            id UUID PRIMARY KEY,
            title VARCHAR(160) NOT NULL,
            summary VARCHAR(300) NOT NULL,
            source_name VARCHAR(120) NOT NULL,
            source_url VARCHAR(2048) NOT NULL,
            published_at TIMESTAMPTZ NOT NULL,
            category TEXT NOT NULL,
            locale VARCHAR(35) NOT NULL DEFAULT 'es',
            status TEXT NOT NULL DEFAULT 'draft',
            is_test BOOLEAN NOT NULL DEFAULT false,
            provider TEXT NOT NULL DEFAULT 'manual',
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            approved_at TIMESTAMPTZ,
            CONSTRAINT ck_news_status CHECK (status IN ('draft','approved','published','rejected')),
            CONSTRAINT ck_news_https CHECK (source_url LIKE 'https://%'),
            CONSTRAINT uq_news_source_url UNIQUE (source_url),
            CONSTRAINT ck_news_category CHECK (category IN (
                'ciencia','naturaleza','cultura','comunidad','innovacion','salud_bienestar','otros'
            ))
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_news_status_published_at ON news_items (status, published_at)")


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_news_status_published_at")
    op.execute("DROP TABLE IF EXISTS news_items")
