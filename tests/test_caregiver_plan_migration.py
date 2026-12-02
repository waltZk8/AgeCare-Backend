import unittest
from io import StringIO
from unittest.mock import patch
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic import command
from app.core.config import get_settings
import test_fg_migrations as shared
class PlanMigrationTests(unittest.TestCase):
    def test_sqlite_up_down_and_guard(self):
        migration=shared.migration('20261213_caregiver_plan.py');engine=sa.create_engine('sqlite:///:memory:')
        with engine.begin() as c:
            c.execute(sa.text('CREATE TABLE caregiver_listings(user_id TEXT PRIMARY KEY)'))
            with Operations.context(MigrationContext.configure(c)):
                migration.upgrade();self.assertIn('care_job_offers',sa.inspect(c).get_table_names());migration.downgrade();migration.upgrade()
                c.execute(sa.text("INSERT INTO premium_profiles VALUES ('u',false)"))
                with self.assertRaises(RuntimeError):migration.downgrade()
        engine.dispose()
    def test_one_head_and_postgres_sql(self):
        out=StringIO();cfg=Config(output_buffer=out);cfg.set_main_option('script_location',str(shared.ROOT/'alembic'))
        scripts=ScriptDirectory.from_config(cfg);self.assertEqual(scripts.get_heads(),['caregiver_plan_20261213']);self.assertEqual(scripts.get_revision('caregiver_plan_20261213').down_revision,'photo_reactions_20261212')
        settings=get_settings().model_copy(update={'database_url':'postgresql+asyncpg://fixture:fixture@localhost:1/offline','database_ssl':False})
        with patch('app.core.config.get_settings',return_value=settings):command.upgrade(cfg,'photo_reactions_20261212:caregiver_plan_20261213',sql=True);command.downgrade(cfg,'caregiver_plan_20261213:photo_reactions_20261212',sql=True)
        self.assertIn('RAISE EXCEPTION',out.getvalue());self.assertNotIn('DELETE FROM',out.getvalue())
