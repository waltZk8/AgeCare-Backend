"""Prepara la base para cifrar mensajes y datos médicos.

El ánimo diario se deducía leyendo el texto del mensaje en la base. Pasa a una
columna propia para que el semáforo siga funcionando con el texto cifrado.
"""
from alembic import context, op
import sqlalchemy as sa

revision = 'sensitive_text_20261214'
down_revision = 'caregiver_plan_20261213'

MOOD_SQL = """UPDATE circle_messages SET mood = CASE
WHEN lower(text) LIKE 'hoy me siento bien.%' THEN 'bien'
WHEN lower(text) LIKE 'hoy me siento regular.%' THEN 'regular'
WHEN lower(text) LIKE 'hoy me siento mal.%' THEN 'mal' END"""

VIEW_SQL = """CREATE VIEW daily_checkins AS
SELECT id AS message_id, patient_id, created_at, mood
FROM circle_messages WHERE author_role='elder' AND mood IS NOT NULL"""

# El texto cifrado es más largo que el original.
WIDEN = (
    ('medications', 'name'), ('medications', 'dose'),
    ('scheduled_doses', 'name'), ('scheduled_doses', 'dose'), ('scheduled_doses', 'reason'),
)


def upgrade():
    op.add_column('circle_messages', sa.Column('mood', sa.String(8), nullable=True))
    op.execute(MOOD_SQL)
    op.execute('DROP VIEW daily_checkins')
    op.execute(VIEW_SQL)
    # SQLite no aplica el largo de VARCHAR.
    if context.get_context().dialect.name == 'postgresql':
        for table, column in WIDEN:
            op.execute(f'ALTER TABLE {table} ALTER COLUMN {column} TYPE TEXT')
        op.execute('ALTER TABLE patients ALTER COLUMN conditions TYPE TEXT[]')


def downgrade():
    # Volver atrás con textos cifrados dejaría la app mostrando datos ilegibles.
    if not context.is_offline_mode():
        sealed = op.get_bind().scalar(sa.text(
            'SELECT count(*) FROM circle_messages WHERE substr(text, 1, 1) = :mark'), {'mark': '\x01'})
        if sealed:
            raise RuntimeError('Hay datos cifrados: no se puede revertir esta migración.')
    op.execute('DROP VIEW daily_checkins')
    op.execute("""CREATE VIEW daily_checkins AS
SELECT id AS message_id, patient_id, created_at,
CASE WHEN lower(text) LIKE 'hoy me siento bien.%' THEN 'bien'
     WHEN lower(text) LIKE 'hoy me siento regular.%' THEN 'regular'
     WHEN lower(text) LIKE 'hoy me siento mal.%' THEN 'mal' END AS mood
FROM circle_messages WHERE author_role='elder' AND (
lower(text) LIKE 'hoy me siento bien.%' OR
lower(text) LIKE 'hoy me siento regular.%' OR
lower(text) LIKE 'hoy me siento mal.%')""")
    op.drop_column('circle_messages', 'mood')
