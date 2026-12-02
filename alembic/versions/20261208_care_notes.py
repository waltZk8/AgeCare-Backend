"""Append-only incidents and shift handover after dose alerts."""
from alembic import op
import sqlalchemy as sa
revision = 'care_notes_20261208'
down_revision = 'dose_alerts_20261207'

def upgrade():
    op.create_table('care_notes',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('patient_id', sa.Uuid(), sa.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False),
        sa.Column('author_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('request_hash', sa.String(64), nullable=False),
        sa.Column('kind', sa.String(16), nullable=False),
        sa.Column('incident_type', sa.String(60)), sa.Column('body', sa.Text(), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('patient_id','author_id','client_id',name='uq_care_note_request'),
        sa.CheckConstraint("kind IN ('incident','handover')",name='ck_care_note_kind'),
        sa.CheckConstraint("(kind='incident' AND incident_type IS NOT NULL) OR (kind='handover' AND incident_type IS NULL)",name='ck_care_note_type'))
    op.create_index('ix_care_notes_patient_id','care_notes',['patient_id'])

def downgrade():
    if op.get_context().dialect.name == 'postgresql':
        op.execute('LOCK TABLE care_notes IN ACCESS EXCLUSIVE MODE')
        op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM care_notes) THEN RAISE EXCEPTION 'Back up care notes before downgrade'; END IF; END $$;")
    elif op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM care_notes')):
        raise RuntimeError('Back up care notes before downgrade')
    op.drop_table('care_notes')
