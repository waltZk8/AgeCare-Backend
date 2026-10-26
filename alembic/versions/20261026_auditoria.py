"""Edición y archivo recuperable de fichas; invitaciones y adjuntos de chat."""
from alembic import op
import sqlalchemy as sa
revision = 'auditoria_20261026'
down_revision = 'product_20261026'
branch_labels = None
depends_on = None

def upgrade():
    op.add_column('patients', sa.Column('version', sa.Integer(), nullable=False, server_default='1'))
    op.add_column('patients', sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_patients_archived_at', 'patients', ['archived_at'])
    op.add_column('circle_invitations', sa.Column('delivery_status', sa.String(24), nullable=False, server_default='unknown'))
    op.add_column('circle_invitations', sa.Column('last_sent_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('circle_messages', sa.Column('client_id', sa.Uuid(), nullable=True))
    op.add_column('circle_messages', sa.Column('request_hash', sa.String(64), nullable=True))
    op.create_index('uq_circle_message_client', 'circle_messages', ['author_id', 'client_id'], unique=True)
    op.create_table('circle_attachments', sa.Column('message_id', sa.Uuid(), sa.ForeignKey('circle_messages.id', ondelete='CASCADE'), primary_key=True), sa.Column('patient_id', sa.Uuid(), sa.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False), sa.Column('kind', sa.String(8), nullable=False), sa.Column('media_type', sa.String(40), nullable=False), sa.Column('size_bytes', sa.Integer(), nullable=False), sa.Column('duration_ms', sa.Integer(), nullable=True), sa.Column('content', sa.LargeBinary(), nullable=False))
    op.create_index('ix_circle_attachments_patient_id', 'circle_attachments', ['patient_id'])

def downgrade():
    op.drop_table('circle_attachments')
    op.drop_index('uq_circle_message_client', table_name='circle_messages')
    op.drop_column('circle_messages', 'request_hash')
    op.drop_column('circle_messages', 'client_id')
    op.drop_column('circle_invitations', 'last_sent_at')
    op.drop_column('circle_invitations', 'delivery_status')
    op.drop_index('ix_patients_archived_at', table_name='patients')
    op.drop_column('patients', 'archived_at')
    op.drop_column('patients', 'version')
