"""Store acceptance of versioned terms."""
from alembic import op
import sqlalchemy as sa

revision = "terms_20261116"
down_revision = "support_20261116"


def upgrade():
    op.create_table(
        "terms_acceptances",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("version", sa.String(64), primary_key=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade():
    op.drop_table("terms_acceptances")
