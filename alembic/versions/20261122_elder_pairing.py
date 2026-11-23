"""Add assisted elder accounts and one-use pairings."""

from alembic import context, op
import sqlalchemy as sa

# Register the model for schema comparison, without loading application
# settings when a command only inspects the revision graph (e.g. heads).
if getattr(context, "config", None) is not None:
    from app.models.elder_pairing import ElderPairing  # noqa: F401

revision = "elder_pairing_20261122"
down_revision = "spike_20261121"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("account_kind", sa.String(8), server_default="standard", nullable=False))
    op.create_check_constraint(
        "ck_users_account_kind", "users", "account_kind IN ('standard', 'assisted')",
    )
    op.create_table(
        "elder_pairings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("secret_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("short_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(timezone=True)),
        sa.Column("redeemed_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "uq_elder_pairings_active_patient", "elder_pairings", ["patient_id"],
        unique=True,
        postgresql_where=sa.text("redeemed_at IS NULL AND cancelled_at IS NULL"),
    )
    op.create_index("ix_elder_pairings_patient_created", "elder_pairings", ["patient_id", "created_at"])
    op.create_index("ix_elder_pairings_creator_created", "elder_pairings", ["created_by", "created_at"])


def downgrade():
    op.execute("LOCK TABLE users, elder_pairings IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users WHERE account_kind = 'assisted')
               OR EXISTS (SELECT 1 FROM elder_pairings) THEN
                RAISE EXCEPTION 'No se puede revertir la vinculación QR: conserva las cuentas asistidas y los emparejamientos existentes';
            END IF;
        END; $$
    """)
    op.drop_table("elder_pairings")
    op.drop_constraint("ck_users_account_kind", "users", type_="check")
    op.drop_column("users", "account_kind")
