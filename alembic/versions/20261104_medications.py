"""Planes de medicamentos y dosis auditables; no elimina información previa."""

from alembic import op
import sqlalchemy as sa

revision = "medications_20261104"
down_revision = "auditoria_20261026"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "medications",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "patient_id",
            sa.Uuid(),
            sa.ForeignKey("patients.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("dose", sa.String(120), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("times", sa.JSON(), nullable=False),
        sa.Column("days_of_week", sa.JSON(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("discontinued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("patient_id", "client_id", name="uq_medication_retry"),
    )
    op.create_index("ix_medications_patient_id", "medications", ["patient_id"])
    op.create_table(
        "scheduled_doses",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "patient_id",
            sa.Uuid(),
            sa.ForeignKey("patients.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "medication_id", sa.Uuid(), sa.ForeignKey("medications.id"), nullable=False
        ),
        sa.Column("plan_version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("dose", sa.String(120), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("logged_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("logged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.UniqueConstraint(
            "medication_id", "plan_version", "scheduled_at", name="uq_scheduled_dose"
        ),
    )
    op.create_index("ix_scheduled_doses_patient_id", "scheduled_doses", ["patient_id"])
    op.create_index(
        "ix_scheduled_doses_scheduled_at", "scheduled_doses", ["scheduled_at"]
    )


def downgrade():
    raise RuntimeError(
        "No se permite borrar el historial de medicación automáticamente. Usa una migración correctiva revisada."
    )
