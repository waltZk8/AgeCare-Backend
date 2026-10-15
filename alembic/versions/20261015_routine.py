"""Actividades cotidianas con horario y cumplimiento compartidos."""
from alembic import op
import sqlalchemy as sa
revision = 'routine_20261015'
down_revision = 'marketplace_20261015'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('routine_activities',
        sa.Column('id',sa.UUID(),primary_key=True),
        sa.Column('patient_id',sa.UUID(),sa.ForeignKey('patients.id',ondelete='CASCADE'),nullable=False),
        sa.Column('author_id',sa.UUID(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('client_id',sa.UUID(),nullable=False),
        sa.Column('title',sa.String(120),nullable=False),
        sa.Column('notes',sa.Text(),nullable=False,server_default=''),
        sa.Column('scheduled_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('completed_at',sa.DateTime(timezone=True),nullable=True),
        sa.Column('completed_by',sa.UUID(),sa.ForeignKey('users.id'),nullable=True),
        sa.Column('version',sa.Integer(),nullable=False,server_default='1'),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.UniqueConstraint('patient_id','client_id',name='uq_routine_retry'))
    op.create_index('ix_routine_activities_patient_id','routine_activities',['patient_id'])
    op.create_index('ix_routine_activities_scheduled_at','routine_activities',['scheduled_at'])


def downgrade():
    op.drop_table('routine_activities')
