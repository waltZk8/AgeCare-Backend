"""Timestamp support replies for the private notification inbox."""
from alembic import op
import sqlalchemy as sa

revision = "support_notices_20261116"
down_revision = "terms_20261116"


def upgrade():
    op.add_column("support_tickets", sa.Column("replied_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("support_tickets", "replied_at")
