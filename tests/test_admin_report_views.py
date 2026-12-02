from io import StringIO
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.core.config import get_settings

REVISION = "admin_report_views_20261201"
PRIOR = "mobile_notices_20261201"


class AdminReportViewsMigrationTests(unittest.TestCase):
    def setUp(self):
        self.output = StringIO()
        self.config = Config(output_buffer=self.output)
        self.config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
        self.scripts = ScriptDirectory.from_config(self.config)

    def sql(self, run, span):
        settings = get_settings().model_copy(update={
            "database_url": "postgresql+asyncpg://localhost:1/offline_schema", "database_ssl": False,
        })
        self.output.seek(0)
        self.output.truncate()
        with patch("app.core.config.get_settings", return_value=settings):
            run(self.config, span, sql=True)
        return " ".join(self.output.getvalue().split())

    def test_single_chain_that_can_ship_on_top_of_production(self):
        # Se puede publicar sola sobre producción; lo pendiente continúa después de ella.
        heads = self.scripts.get_heads()
        self.assertEqual(len(heads), 1)
        self.assertEqual(self.scripts.get_revision(REVISION).down_revision, PRIOR)
        ancestors = {item.revision for item in self.scripts.iterate_revisions(heads[0], "base")}
        self.assertIn(REVISION, ancestors)

    def test_views_expose_only_the_agreed_columns(self):
        sql = self.sql(command.upgrade, f"{PRIOR}:{REVISION}")
        self.assertIn("CREATE SCHEMA IF NOT EXISTS app_reportes", sql)
        self.assertIn(
            "CREATE VIEW app_reportes.admin_usuarios AS SELECT id AS user_id, "
            "profile_role::text AS app_role, created_at, NULL::timestamptz AS deleted_at FROM users", sql)
        subscriptions = re.search(r"CREATE VIEW app_reportes\.admin_suscripciones AS SELECT (.*?) WHERE false", sql)
        self.assertIsNotNone(subscriptions)
        self.assertEqual(re.findall(r"NULL::(\w+) AS (\w+)", subscriptions.group(1)), [
            ("uuid", "subscription_id"), ("uuid", "user_id"), ("text", "plan_code"), ("text", "status"),
            ("timestamptz", "started_at"), ("timestamptz", "cancelled_at"),
            ("text", "last_charge_status"), ("timestamptz", "last_charge_at"),
        ])
        for private in ("email", "full_name", "phone", "password"):
            self.assertNotIn(private, sql)

    def test_grants_only_reading_and_only_if_the_role_exists(self):
        sql = self.sql(command.upgrade, f"{PRIOR}:{REVISION}")
        self.assertIn("IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'agecare_admin_jobs')", sql)
        self.assertEqual(re.findall(r"GRANT .*?;", sql), [
            "GRANT USAGE ON SCHEMA app_reportes TO agecare_admin_jobs;",
            "GRANT SELECT ON app_reportes.admin_usuarios, app_reportes.admin_suscripciones TO agecare_admin_jobs;",
        ])
        self.assertNotIn("CREATE ROLE", sql)

    def test_manual_grant_script_matches_the_migration(self):
        script = (Path(__file__).resolve().parents[1] / "docs" / "sql" / "permisos_app_reportes.sql").read_text("utf-8")
        statements = " ".join(line for line in script.splitlines() if not line.lstrip().startswith("--"))
        self.assertEqual(re.findall(r"GRANT .*?;", " ".join(statements.split())), [
            "GRANT USAGE ON SCHEMA app_reportes TO agecare_admin_jobs;",
            "GRANT SELECT ON app_reportes.admin_usuarios, app_reportes.admin_suscripciones TO agecare_admin_jobs;",
        ])

    def test_downgrade_removes_only_the_views(self):
        sql = self.sql(command.downgrade, f"{REVISION}:{PRIOR}")
        self.assertIn("DROP VIEW app_reportes.admin_suscripciones", sql)
        self.assertIn("DROP VIEW app_reportes.admin_usuarios", sql)
        self.assertIn("DROP SCHEMA app_reportes", sql)
        self.assertNotIn("CASCADE", sql)
        self.assertNotIn("DROP TABLE", sql)


if __name__ == "__main__":
    unittest.main()
