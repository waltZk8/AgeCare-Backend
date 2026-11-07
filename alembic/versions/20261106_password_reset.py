"""One-use password recovery, hash only."""
from alembic import op
import sqlalchemy as sa

revision = 'password_reset_20261106'
down_revision = 'vitals_20261104'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('password_resets',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('token_hash', sa.String(64), nullable=False, unique=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True)))
    op.create_index('ix_password_resets_user_created', 'password_resets', ['user_id', 'created_at'])


def downgrade():
    op.drop_table('password_resets')
