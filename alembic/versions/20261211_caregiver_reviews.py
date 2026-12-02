"""Caregiver reviews and the existing moderation queue, without data removal."""
from alembic import op
import sqlalchemy as sa

revision = 'caregiver_reviews_20261211'
down_revision = 'daily_wellbeing_20261210'


def upgrade():
    op.create_table('caregiver_reviews',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('caregiver_id', sa.Uuid(), sa.ForeignKey('caregiver_listings.user_id'), nullable=False),
        sa.Column('author_id', sa.Uuid(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('stars', sa.Integer(), nullable=False),
        sa.Column('comment', sa.String(500), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('author_id','caregiver_id',name='uq_caregiver_review_author'),
        sa.CheckConstraint('stars >= 1 AND stars <= 5',name='ck_caregiver_review_stars'),
        sa.CheckConstraint('length(comment) >= 1 AND length(comment) <= 500',name='ck_caregiver_review_comment'))
    op.create_index('ix_caregiver_reviews_caregiver_id','caregiver_reviews',['caregiver_id'])
    with op.batch_alter_table('content_reports') as b:
        b.drop_constraint('ck_report_content_type',type_='check')
        b.create_check_constraint('ck_report_content_type',"content_type IN ('caregiver_profile','message','photo','news','review')")


def downgrade():
    if op.get_context().dialect.name == 'postgresql':
        op.execute('LOCK TABLE caregiver_reviews, content_reports IN ACCESS EXCLUSIVE MODE')
        op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM caregiver_reviews) OR EXISTS (SELECT 1 FROM content_reports WHERE content_type='review') THEN RAISE EXCEPTION 'Preserve reviews and reports before downgrade'; END IF; END $$;")
    elif op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM caregiver_reviews')) or op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM content_reports WHERE content_type='review'")):
        raise RuntimeError('Preserve reviews and reports before downgrade')
    with op.batch_alter_table('content_reports') as b:
        b.drop_constraint('ck_report_content_type',type_='check')
        b.create_check_constraint('ck_report_content_type',"content_type IN ('caregiver_profile','message','photo','news')")
    op.drop_table('caregiver_reviews')
