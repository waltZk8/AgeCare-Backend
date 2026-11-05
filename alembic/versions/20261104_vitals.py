"""Lecturas trazables del prototipo, sin clasificaciones clínicas."""

from alembic import op
import sqlalchemy as sa

revision = "vitals_20261104"
down_revision = "medications_20261104"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "vital_readings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "patient_id",
            sa.Uuid(),
            sa.ForeignKey("patients.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.String(24), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("unit", sa.String(16), nullable=False),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(24), nullable=False),
        sa.UniqueConstraint("patient_id", "client_id", name="uq_vital_client"),
        sa.UniqueConstraint(
            "patient_id", "type", "measured_at", "source", name="uq_vital_sample"
        ),
    )
    op.create_index("ix_vital_readings_patient_id", "vital_readings", ["patient_id"])
    op.create_index("ix_vital_readings_measured_at", "vital_readings", ["measured_at"])


def downgrade():
    raise RuntimeError(
        "La eliminación de lecturas requiere una migración correctiva revisada."
    )
