"""Premium display and work offers; subscriptions already exist."""
from alembic import op
import sqlalchemy as sa
revision='caregiver_plan_20261213'
down_revision='photo_reactions_20261212'
def upgrade():
    op.create_table('premium_profiles',sa.Column('user_id',sa.Uuid(),sa.ForeignKey('caregiver_listings.user_id'),primary_key=True),sa.Column('featured',sa.Boolean(),nullable=False))
    op.create_table('care_job_offers',sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('title',sa.String(120),nullable=False),sa.Column('description',sa.String(1000),nullable=False),sa.Column('contact',sa.String(200),nullable=False),sa.Column('active',sa.Boolean(),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False))
def downgrade():
    if op.get_context().dialect.name=='postgresql':
        op.execute('LOCK TABLE premium_profiles,care_job_offers IN ACCESS EXCLUSIVE MODE')
        op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM premium_profiles) OR EXISTS (SELECT 1 FROM care_job_offers) THEN RAISE EXCEPTION 'Preserve premium data before downgrade'; END IF; END $$;")
    elif op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM premium_profiles')) or op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM care_job_offers')):
        raise RuntimeError('Preserve premium data before downgrade')
    op.drop_table('care_job_offers');op.drop_table('premium_profiles')
