"""Separate memories from clinical photographs without changing image bytes."""
import sqlalchemy as sa
from alembic import op

revision = 'photo_categories_20261204'
down_revision = 'help_response_20261203'


def upgrade():
    op.add_column('circle_photos', sa.Column('category', sa.String(16), nullable=False, server_default='general'))
    op.add_column('circle_photos', sa.Column('control_id', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_photo_control', 'circle_photos', 'care_controls', ['control_id'], ['id'], ondelete='SET NULL')
    op.create_check_constraint('ck_photo_category', 'circle_photos', "category IN ('general', 'clinical')")
    op.create_check_constraint('ck_photo_control_category', 'circle_photos', "control_id IS NULL OR category = 'clinical'")


def downgrade():
    # Keep every image, including clinical images; only classification is reverted.
    op.drop_constraint('ck_photo_control_category', 'circle_photos', type_='check')
    op.drop_constraint('ck_photo_category', 'circle_photos', type_='check')
    op.drop_constraint('fk_photo_control', 'circle_photos', type_='foreignkey')
    op.drop_column('circle_photos', 'control_id')
    op.drop_column('circle_photos', 'category')
