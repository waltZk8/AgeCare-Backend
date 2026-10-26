"""Sesiones revocables, archivos profesionales privados y lectura de avisos."""
from alembic import op
import sqlalchemy as sa

revision = 'product_20261026'
down_revision = 'routine_20261015'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('refresh_sessions',
        sa.Column('id',sa.UUID(),primary_key=True),
        sa.Column('family_id',sa.UUID(),nullable=False),
        sa.Column('user_id',sa.UUID(),sa.ForeignKey('users.id',ondelete='CASCADE'),nullable=False),
        sa.Column('token_hash',sa.String(64),nullable=False,unique=True),
        sa.Column('origin',sa.String(255)),
        sa.Column('expires_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('used_at',sa.DateTime(timezone=True)),
        sa.Column('revoked_at',sa.DateTime(timezone=True)),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    for column in ('family_id','user_id','expires_at'):
        op.create_index('ix_refresh_sessions_'+column,'refresh_sessions',[column])
    op.create_table('professional_assets',
        sa.Column('user_id',sa.UUID(),sa.ForeignKey('users.id',ondelete='CASCADE'),primary_key=True),
        sa.Column('kind',sa.String(16),primary_key=True),
        sa.Column('media_type',sa.String(80),nullable=False),
        sa.Column('content',sa.LargeBinary(),nullable=False),
        sa.Column('share_with_families',sa.Boolean(),nullable=False,server_default='false'),
        sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    op.create_table('notice_reads',
        sa.Column('user_id',sa.UUID(),sa.ForeignKey('users.id',ondelete='CASCADE'),primary_key=True),
        sa.Column('notice_key',sa.String(120),primary_key=True),
        sa.Column('read_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    op.create_table('push_subscriptions',
        sa.Column('id',sa.UUID(),primary_key=True),
        sa.Column('user_id',sa.UUID(),sa.ForeignKey('users.id',ondelete='CASCADE'),nullable=False),
        sa.Column('family_id',sa.UUID(),nullable=False),
        sa.Column('endpoint_hash',sa.String(64),unique=True,nullable=False),
        sa.Column('endpoint',sa.String(2048),nullable=False),
        sa.Column('p256dh',sa.String(128),nullable=False),
        sa.Column('auth',sa.String(64),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    op.create_index('ix_push_subscriptions_user_id','push_subscriptions',['user_id'])
    op.create_index('ix_push_subscriptions_family_id','push_subscriptions',['family_id'])


def downgrade():
    op.drop_table('push_subscriptions')
    op.drop_table('notice_reads')
    op.drop_table('professional_assets')
    op.drop_table('refresh_sessions')
