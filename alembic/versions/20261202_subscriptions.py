"""Tabla de suscripciones y vista de la consola sobre ella.

La app todavía no cobra con Flow: la tabla queda vacía hasta que exista el
cobro. La vista app_reportes.admin_suscripciones pasa de estar vacía a leer
esta tabla, con los mismos nombres y tipos ya acordados con la consola.
CREATE OR REPLACE VIEW conserva los permisos que ya tiene el rol de la consola.
"""
from alembic import op
import sqlalchemy as sa

revision = "subscriptions_20261202"
down_revision = "admin_report_views_20261201"

PLANS = "'free', 'gold', 'platinum', 'provider'"


def _postgresql():
    return op.get_context().dialect.name == "postgresql"


def upgrade():
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("plan_code", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.Column("last_charge_status", sa.String(16)),
        sa.Column("last_charge_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.CheckConstraint(f"plan_code IN ({PLANS})", name="ck_subscriptions_plan_code"),
        sa.CheckConstraint("status IN ('active', 'cancelled', 'unpaid')", name="ck_subscriptions_status"),
        sa.CheckConstraint("last_charge_status IS NULL OR last_charge_status IN ('paid', 'rejected', 'pending')",
                           name="ck_subscriptions_last_charge_status"),
        sa.CheckConstraint("status <> 'cancelled' OR cancelled_at IS NOT NULL", name="ck_subscriptions_cancelled_at"),
        sa.CheckConstraint("(last_charge_status IS NULL) = (last_charge_at IS NULL)",
                           name="ck_subscriptions_last_charge"),
    )
    op.create_index("ix_subscriptions_user_id", "subscriptions", ["user_id"])
    op.create_index("uq_subscriptions_open_per_user", "subscriptions", ["user_id"], unique=True,
                    postgresql_where=sa.text("status IN ('active', 'unpaid')"),
                    sqlite_where=sa.text("status IN ('active', 'unpaid')"))
    if not _postgresql():
        return
    op.execute("""
        CREATE OR REPLACE VIEW app_reportes.admin_suscripciones AS
        SELECT id AS subscription_id,
               user_id,
               plan_code::text AS plan_code,
               status::text AS status,
               started_at,
               cancelled_at,
               last_charge_status::text AS last_charge_status,
               last_charge_at
        FROM subscriptions
    """)


def downgrade():
    if _postgresql():
        op.execute("""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM subscriptions) THEN
                    RAISE EXCEPTION 'Respalda y resuelve las suscripciones antes de revertir';
                END IF;
            END
            $$
        """)
        # Primero la vista: PostgreSQL no deja borrar la tabla que la vista lee.
        op.execute("""
            CREATE OR REPLACE VIEW app_reportes.admin_suscripciones AS
            SELECT NULL::uuid AS subscription_id,
                   NULL::uuid AS user_id,
                   NULL::text AS plan_code,
                   NULL::text AS status,
                   NULL::timestamptz AS started_at,
                   NULL::timestamptz AS cancelled_at,
                   NULL::text AS last_charge_status,
                   NULL::timestamptz AS last_charge_at
            WHERE false
        """)
    op.drop_index("uq_subscriptions_open_per_user", table_name="subscriptions")
    op.drop_index("ix_subscriptions_user_id", table_name="subscriptions")
    op.drop_table("subscriptions")
