"""Allow an invitation recipient to decline without consuming its token."""
from alembic import op

revision = "invitation_declined_20261120"
down_revision = "news_20261120"


def upgrade():
    op.execute("ALTER TABLE circle_invitations ADD COLUMN IF NOT EXISTS declined_at TIMESTAMPTZ NULL")


def downgrade():
    op.execute("ALTER TABLE circle_invitations DROP COLUMN IF EXISTS declined_at")
