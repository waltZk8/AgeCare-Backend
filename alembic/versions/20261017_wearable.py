"""Telemetría con procedencia separada e importaciones idempotentes."""
from alembic import op
import sqlalchemy as sa

revision = 'wearable_20261017'
down_revision = 'routine_20261015'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('wearable_connections',
        sa.Column('id', sa.UUID(), primary_key=True),
        sa.Column('patient_id', sa.UUID(), sa.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False, unique=True),
        sa.Column('mode', sa.String(16), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False))
    op.create_table('wearable_readings',
        sa.Column('id', sa.UUID(), primary_key=True),
        sa.Column('connection_id', sa.UUID(), sa.ForeignKey('wearable_connections.id', ondelete='CASCADE'), nullable=False),
        sa.Column('source', sa.String(16), nullable=False),
        sa.Column('metric', sa.String(24), nullable=False),
        sa.Column('measured_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('duration_ms', sa.Integer(), nullable=False),
        sa.Column('value', sa.Float(), nullable=False),
        sa.UniqueConstraint('connection_id', 'source', 'metric', 'measured_at', 'duration_ms', name='uq_wearable_sample'))
    op.create_index('ix_wearable_readings_connection_id', 'wearable_readings', ['connection_id'])
    op.create_index('ix_wearable_readings_measured_at', 'wearable_readings', ['measured_at'])
    op.create_table('wearable_imports',
        sa.Column('id', sa.UUID(), primary_key=True),
        sa.Column('connection_id', sa.UUID(), sa.ForeignKey('wearable_connections.id', ondelete='CASCADE'), nullable=False),
        sa.Column('client_id', sa.UUID(), nullable=False),
        sa.Column('source', sa.String(16), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('imported', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('connection_id', 'client_id', name='uq_wearable_import_retry'))
    op.create_index('ix_wearable_imports_connection_id', 'wearable_imports', ['connection_id'])


def downgrade():
    op.drop_table('wearable_imports')
    op.drop_table('wearable_readings')
    op.drop_table('wearable_connections')
