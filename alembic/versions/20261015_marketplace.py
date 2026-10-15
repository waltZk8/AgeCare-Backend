"""Perfiles voluntarios y consultas privadas Familia-Cuidador."""
from alembic import op
import sqlalchemy as sa
revision = 'marketplace_20261015'
down_revision = 'shared_care_20261014'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('caregiver_listings',
        sa.Column('user_id', sa.UUID(), sa.ForeignKey('users.id'), primary_key=True),
        sa.Column('display_name', sa.String(80), nullable=False),
        sa.Column('commune', sa.String(80), nullable=False),
        sa.Column('introduction', sa.Text(), nullable=False),
        sa.Column('services', sa.String(400), nullable=False),
        sa.Column('availability', sa.String(200), nullable=False),
        sa.Column('years_experience', sa.Integer(), nullable=False),
        sa.Column('published', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.CheckConstraint('years_experience >= 0 AND years_experience <= 60'))
    op.create_index('ix_caregiver_listings_published', 'caregiver_listings', ['published'])
    op.create_table('care_inquiries',
        sa.Column('id', sa.UUID(), primary_key=True),
        sa.Column('family_id', sa.UUID(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('caregiver_id', sa.UUID(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('status', sa.String(16), nullable=False, server_default='pending'),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('family_id', 'caregiver_id', name='uq_care_inquiry_pair'),
        sa.CheckConstraint("status IN ('pending', 'responded', 'accepted', 'discarded')"))
    for field in ('family_id', 'caregiver_id'):
        op.create_index('ix_care_inquiries_'+field, 'care_inquiries', [field])
    op.create_table('inquiry_messages',
        sa.Column('id', sa.UUID(), primary_key=True),
        sa.Column('inquiry_id', sa.UUID(), sa.ForeignKey('care_inquiries.id', ondelete='CASCADE'), nullable=False),
        sa.Column('author_id', sa.UUID(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('author_id', 'client_id', name='uq_inquiry_message_retry'))
    op.create_index('ix_inquiry_messages_inquiry_id', 'inquiry_messages', ['inquiry_id'])


def downgrade():
    op.drop_table('inquiry_messages')
    op.drop_table('care_inquiries')
    op.drop_table('caregiver_listings')
