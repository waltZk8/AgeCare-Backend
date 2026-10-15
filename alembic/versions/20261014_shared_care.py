"""Controles por fecha y fotos privadas del círculo."""
from alembic import op
import sqlalchemy as sa
revision = 'shared_care_20261014'
down_revision = 'circle_email_20261014'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('care_controls',
        sa.Column('id', sa.UUID(), primary_key=True),
        sa.Column('patient_id', sa.UUID(), sa.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False),
        sa.Column('author_id', sa.UUID(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('control_date', sa.Date(), nullable=False), sa.Column('notes', sa.Text(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_index('ix_care_controls_patient_id', 'care_controls', ['patient_id'])
    op.create_table('circle_photos',
        sa.Column('id', sa.UUID(), primary_key=True),
        sa.Column('patient_id', sa.UUID(), sa.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False),
        sa.Column('author_id', sa.UUID(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('caption', sa.String(200), nullable=False), sa.Column('image', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_index('ix_circle_photos_patient_id', 'circle_photos', ['patient_id'])
    lock = op.create_table('photo_storage_lock', sa.Column('id', sa.Integer(), primary_key=True))
    op.bulk_insert(lock, [{'id': 1}])


def downgrade():
    op.drop_table('circle_photos')
    op.drop_table('care_controls')
    op.drop_table('photo_storage_lock')
