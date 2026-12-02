"""Private photo hearts, following the actual K head."""
from alembic import op
import sqlalchemy as sa
revision='photo_reactions_20261212'
down_revision='caregiver_reviews_20261211'
def upgrade():
    op.create_table('photo_reactions',sa.Column('photo_id',sa.Uuid(),sa.ForeignKey('circle_photos.id',ondelete='CASCADE'),primary_key=True),sa.Column('user_id',sa.Uuid(),sa.ForeignKey('users.id'),primary_key=True),sa.Column('active',sa.Boolean(),nullable=False))
def downgrade():
    if op.get_context().dialect.name=='postgresql':
        op.execute('LOCK TABLE photo_reactions IN ACCESS EXCLUSIVE MODE')
        op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM photo_reactions) THEN RAISE EXCEPTION 'Preserve reactions before downgrade'; END IF; END $$;")
    elif op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM photo_reactions')):
        raise RuntimeError('Preserve reactions before downgrade')
    op.drop_table('photo_reactions')
