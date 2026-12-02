"""Extend G's alert infrastructure without removing dose history."""
from alembic import op
import sqlalchemy as sa

revision = 'vital_alerts_20261209'
down_revision = 'care_notes_20261208'


def upgrade():
    with op.batch_alter_table('vital_readings') as b:
        b.drop_constraint('ck_vital_source', type_='check')
        b.create_check_constraint('ck_vital_source', "source IN ('simulator','wearable','manual')")
    op.create_table('vital_thresholds',
        sa.Column('patient_id', sa.Uuid(), sa.ForeignKey('patients.id', ondelete='CASCADE'), primary_key=True),
        *(sa.Column(name, sa.Float(), nullable=False) for name in ('heart_min','heart_max','spo2_min','spo2_max')),
        sa.Column('updated_by', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('heart_min >= 20 AND heart_min < heart_max AND heart_max <= 300 AND spo2_min >= 50 AND spo2_min < spo2_max AND spo2_max <= 100', name='ck_vital_threshold_ranges'))
    with op.batch_alter_table('dose_alerts') as b:
        b.alter_column('dose_id', existing_type=sa.Uuid(), nullable=True)
        b.add_column(sa.Column('kind', sa.String(16), nullable=False, server_default='dose'))
        b.add_column(sa.Column('vital_id', sa.Uuid(), sa.ForeignKey('vital_readings.id', ondelete='CASCADE', name='fk_alert_vital')))
        b.add_column(sa.Column('help_id', sa.Uuid(), sa.ForeignKey('help_alerts.id', ondelete='SET NULL', name='fk_alert_help')))
        b.add_column(sa.Column('event_client_id', sa.Uuid()))
        b.add_column(sa.Column('event_at', sa.DateTime(timezone=True)))
        b.add_column(sa.Column('source', sa.String(24)))
        b.create_unique_constraint('uq_dose_alert_vital', ['vital_id'])
        b.create_unique_constraint('uq_dose_alert_help', ['help_id'])
        b.create_unique_constraint('uq_dose_alert_event', ['patient_id','event_client_id'])
        b.create_check_constraint('ck_care_alert_source', "(kind='dose' AND dose_id IS NOT NULL AND vital_id IS NULL AND event_client_id IS NULL) OR (kind='vital' AND dose_id IS NULL AND vital_id IS NOT NULL AND event_client_id IS NULL) OR (kind='fall' AND dose_id IS NULL AND vital_id IS NULL AND event_client_id IS NOT NULL AND event_at IS NOT NULL)")


def downgrade():
    if op.get_context().dialect.name == 'postgresql':
        op.execute('LOCK TABLE dose_alerts, vital_thresholds, vital_readings IN ACCESS EXCLUSIVE MODE')
        op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM dose_alerts WHERE kind <> 'dose') OR EXISTS (SELECT 1 FROM vital_thresholds) OR EXISTS (SELECT 1 FROM vital_readings WHERE source='manual') THEN RAISE EXCEPTION 'Preserve clinical alert history and thresholds before downgrade'; END IF; END $$;")
    elif op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM dose_alerts WHERE kind <> 'dose'")) or op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM vital_thresholds')) or op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM vital_readings WHERE source='manual'")):
        raise RuntimeError('Preserve clinical alert history and thresholds before downgrade')
    with op.batch_alter_table('dose_alerts') as b:
        b.drop_constraint('ck_care_alert_source', type_='check')
        for name in ('uq_dose_alert_event','uq_dose_alert_help','uq_dose_alert_vital'):
            b.drop_constraint(name, type_='unique')
        b.drop_constraint('fk_alert_help', type_='foreignkey')
        b.drop_constraint('fk_alert_vital', type_='foreignkey')
        for name in ('source','event_at','event_client_id','help_id','vital_id','kind'):
            b.drop_column(name)
        b.alter_column('dose_id', existing_type=sa.Uuid(), nullable=False)
    op.drop_table('vital_thresholds')
    with op.batch_alter_table('vital_readings') as b:
        b.drop_constraint('ck_vital_source', type_='check')
        b.create_check_constraint('ck_vital_source', "source IN ('simulator','wearable')")
