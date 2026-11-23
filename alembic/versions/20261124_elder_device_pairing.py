"""One-use authorizations initiated by the elder's device."""
from alembic import op
import sqlalchemy as sa

revision = "elder_device_pairing_20261124"
down_revision = "support_moderation_20261123"


def upgrade():
    op.create_table(
        "elder_device_pairings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("claim_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("short_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("poll_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id", ondelete="CASCADE")),
        sa.Column("created_elder_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("claimed_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(8), nullable=False, server_default="pending"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('pending','claimed','consumed','expired')", name="ck_device_pairing_status"),
    )
    op.create_index("ix_device_pairings_elder_status", "elder_device_pairings", ["created_elder_id", "status"])
    op.create_index("ix_device_pairings_owner_claimed", "elder_device_pairings", ["claimed_by", "claimed_at"])
    op.create_index("ix_device_pairings_patient_claimed", "elder_device_pairings", ["patient_id", "claimed_at"])


def downgrade():
    op.execute("LOCK TABLE elder_device_pairings IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM elder_device_pairings) THEN
                RAISE EXCEPTION 'Downgrade would discard device pairing data';
            END IF;
        END $$;
    """)
    op.drop_table("elder_device_pairings")
