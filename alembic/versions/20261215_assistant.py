"""Conversaciones privadas del asistente y respuestas a @asistente en el chat."""
from alembic import context, op
import sqlalchemy as sa

revision = 'assistant_20261215'
down_revision = 'sensitive_text_20261214'


def upgrade():
    op.add_column('circle_messages', sa.Column(
        'is_assistant', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        'assistant_conversations',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('patient_id', sa.Uuid(), sa.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('role', sa.String(16), nullable=False),
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_message_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_assistant_conversation_owner', 'assistant_conversations',
                    ['user_id', 'patient_id', 'last_message_at'])
    op.create_table(
        'assistant_messages',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('conversation_id', sa.Uuid(),
                  sa.ForeignKey('assistant_conversations.id', ondelete='CASCADE'), nullable=False),
        sa.Column('sender', sa.String(10), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('detail', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sender IN ('user','assistant')", name='ck_assistant_sender'),
    )
    op.create_index('ix_assistant_messages_conversation_id', 'assistant_messages', ['conversation_id'])


def downgrade():
    if not context.is_offline_mode():
        if op.get_bind().scalar(sa.text('SELECT count(*) FROM assistant_conversations')):
            raise RuntimeError('Hay conversaciones guardadas: no se puede revertir sin perderlas.')
    op.drop_table('assistant_messages')
    op.drop_table('assistant_conversations')
    op.drop_column('circle_messages', 'is_assistant')
