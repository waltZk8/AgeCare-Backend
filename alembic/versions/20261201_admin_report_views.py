"""Vistas de solo lectura para las métricas comerciales de la consola.

La consola de administración consulta con SQL las vistas del esquema
app_reportes, sin permisos sobre las tablas de la app. La app todavía no
registra suscripciones ni cobros: admin_suscripciones tiene las columnas
acordadas y ninguna fila. Cuando exista esa tabla, una migración nueva debe
reemplazar la vista conservando nombres y tipos.

Mientras exista admin_usuarios, PostgreSQL no permite borrar ni cambiar de tipo
users.id, users.profile_role ni users.created_at sin recrear antes la vista.

Si el rol de la consola se crea después de aplicar esta migración, los permisos
se otorgan con docs/sql/permisos_app_reportes.sql.
"""

from alembic import op

revision = "admin_report_views_20261201"
down_revision = "mobile_notices_20261201"


def _postgresql():
    return op.get_context().dialect.name == "postgresql"


def upgrade():
    if not _postgresql():
        return
    op.execute("CREATE SCHEMA IF NOT EXISTS app_reportes")
    op.execute("""
        CREATE VIEW app_reportes.admin_usuarios AS
        SELECT id AS user_id,
               profile_role::text AS app_role,
               created_at,
               NULL::timestamptz AS deleted_at
        FROM users
    """)
    op.execute("""
        CREATE VIEW app_reportes.admin_suscripciones AS
        SELECT NULL::uuid AS subscription_id,
               NULL::uuid AS user_id,
               NULL::text AS plan_code,
               NULL::text AS status,
               NULL::timestamptz AS started_at,
               NULL::timestamptz AS cancelled_at,
               NULL::text AS last_charge_status,
               NULL::timestamptz AS last_charge_at
        WHERE false
    """)
    # El rol lo crea quien administra la base: aquí no se crean cuentas ni claves.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agecare_admin_jobs') THEN
                GRANT USAGE ON SCHEMA app_reportes TO agecare_admin_jobs;
                GRANT SELECT ON app_reportes.admin_usuarios, app_reportes.admin_suscripciones TO agecare_admin_jobs;
            END IF;
        END
        $$
    """)


def downgrade():
    if not _postgresql():
        return
    op.execute("DROP VIEW app_reportes.admin_suscripciones")
    op.execute("DROP VIEW app_reportes.admin_usuarios")
    # Sin CASCADE: si alguien agregó otros objetos al esquema, la reversión se detiene.
    op.execute("DROP SCHEMA app_reportes")
