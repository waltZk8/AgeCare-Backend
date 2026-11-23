"""Consentimientos y lecturas de wearables."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "spike_20261121"
down_revision = "invitation_declined_20261120"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "health_consents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("granted_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("granted_by_role", sa.String(24), nullable=False),
        sa.Column("scope", sa.String(32), nullable=False),
        sa.Column("policy_version", sa.String(64), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("patient_id", "id", name="uq_health_consent_patient_id"),
    )
    op.create_index(
        "uq_health_consent_current", "health_consents", ["patient_id", "scope"],
        unique=True, postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "wearable_connections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(24), nullable=False),
        sa.Column("provider_user_id", sa.String(128), nullable=False),
        sa.Column("provider_slug", sa.String(64)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("consent_id", sa.Uuid(), nullable=False),
        sa.Column("linked_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_sync_at", sa.DateTime(timezone=True)),
        sa.Column("battery_pct", sa.Integer()),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["patient_id", "consent_id"], ["health_consents.patient_id", "health_consents.id"],
            name="fk_wearable_consent_patient", ondelete="CASCADE",
        ),
        sa.CheckConstraint("status IN ('pending','active','revoked')", name="ck_wearable_status"),
        sa.CheckConstraint("battery_pct BETWEEN 0 AND 100", name="ck_wearable_battery"),
        sa.UniqueConstraint("provider", "provider_user_id", name="uq_wearable_provider_user"),
    )
    op.create_index("ix_wearable_connections_patient_id", "wearable_connections", ["patient_id"])
    op.create_index(
        "uq_wearable_active_patient", "wearable_connections", ["patient_id"],
        unique=True, postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "provider_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("provider", sa.String(24), nullable=False),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.UniqueConstraint("event_id", name="uq_provider_event_id"),
    )
    op.add_column("vital_readings", sa.Column("meta", JSONB()))
    op.add_column("vital_readings", sa.Column("provider", sa.String(24)))
    op.create_check_constraint("ck_vital_source", "vital_readings", "source IN ('simulator','wearable')")


def downgrade():
    op.execute("""
        LOCK TABLE vital_readings, health_consents, wearable_connections, provider_events
        IN ACCESS EXCLUSIVE MODE
    """)
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM vital_readings
                       WHERE source = 'wearable' OR meta IS NOT NULL OR provider IS NOT NULL)
               OR EXISTS (SELECT 1 FROM health_consents)
               OR EXISTS (SELECT 1 FROM wearable_connections)
               OR EXISTS (SELECT 1 FROM provider_events) THEN
                RAISE EXCEPTION 'La reversión de Spike requiere preservar los datos existentes';
            END IF;
        END; $$
    """)
    op.drop_constraint("ck_vital_source", "vital_readings", type_="check")
    op.drop_column("vital_readings", "provider")
    op.drop_column("vital_readings", "meta")
    op.drop_table("provider_events")
    op.drop_table("wearable_connections")
    op.drop_table("health_consents")
