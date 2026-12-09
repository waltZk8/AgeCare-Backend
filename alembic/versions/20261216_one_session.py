"""Record the reason a device session was revoked."""
import sqlalchemy as sa
from alembic import op

revision = 'one_session_20261216'
down_revision = 'assistant_20261215'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('refresh_sessions', sa.Column(
        'superseded', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column('refresh_sessions', 'superseded')
