"""Read-only structured projection of existing elder check-in messages."""
from alembic import op

revision = 'daily_wellbeing_20261210'
down_revision = 'vital_alerts_20261209'

VIEW_SQL = """CREATE VIEW daily_checkins AS
SELECT id AS message_id, patient_id, created_at,
CASE WHEN lower(text) LIKE 'hoy me siento bien.%' THEN 'bien'
     WHEN lower(text) LIKE 'hoy me siento regular.%' THEN 'regular'
     WHEN lower(text) LIKE 'hoy me siento mal.%' THEN 'mal' END AS mood
FROM circle_messages WHERE author_role='elder' AND (
lower(text) LIKE 'hoy me siento bien.%' OR
lower(text) LIKE 'hoy me siento regular.%' OR
lower(text) LIKE 'hoy me siento mal.%')"""


def upgrade():
    op.execute(VIEW_SQL)


def downgrade():
    # A derived view has no stored user rows; all original messages remain.
    op.execute('DROP VIEW daily_checkins')
