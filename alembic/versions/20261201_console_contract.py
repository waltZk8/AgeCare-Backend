"""Retiros por moderación y marca de envío del perfil de cuidadora."""
import sqlalchemy as sa
from alembic import op

revision = "console_contract_20261201"
down_revision = "subscriptions_20261202"


def upgrade():
    op.create_table(
        "moderation_removals",
        sa.Column("item_type", sa.String(20), primary_key=True),
        sa.Column("item_id", sa.Uuid(), primary_key=True),
        sa.Column("moderation_item_id", sa.Uuid(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("caregiver_listings", sa.Column("console_digest", sa.String(64)))


def downgrade():
    if op.get_context().dialect.name == "postgresql":
        # Revertir volvería a mostrar contenido que un moderador retiró.
        op.execute("LOCK TABLE moderation_removals IN ACCESS EXCLUSIVE MODE")
        op.execute("""
            DO $$ BEGIN
                IF EXISTS (SELECT 1 FROM moderation_removals) THEN
                    RAISE EXCEPTION 'Downgrade would show content removed by moderation';
                END IF;
            END $$;
        """)
    op.drop_column("caregiver_listings", "console_digest")
    op.drop_table("moderation_removals")
