"""Operational alerts for scheduled doses without confirmation."""
from alembic import op
import sqlalchemy as sa

revision = 'dose_alerts_20261207'
down_revision = 'console_retry_20261206'


def upgrade():
    op.create_table('dose_alerts',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('patient_id', sa.Uuid(), sa.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False),
        sa.Column('dose_id', sa.Uuid(), sa.ForeignKey('scheduled_doses.id', ondelete='CASCADE'), nullable=False),
        sa.Column('detected_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('attended_at', sa.DateTime(timezone=True)),
        sa.Column('attended_by', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('push_attempted_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('dose_id', name='uq_dose_alert_dose'))
    op.create_index('ix_dose_alerts_patient_id', 'dose_alerts', ['patient_id'])


def downgrade():
    # A rollback must not silently discard an alert or its handling history.
    if op.get_context().dialect.name == 'postgresql':
        op.execute('LOCK TABLE dose_alerts IN ACCESS EXCLUSIVE MODE')
        op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM dose_alerts) THEN RAISE EXCEPTION 'Back up dose alerts before downgrade'; END IF; END $$;")
    elif op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM dose_alerts')):
        raise RuntimeError('Back up dose alerts before downgrade')
    op.drop_table('dose_alerts')
