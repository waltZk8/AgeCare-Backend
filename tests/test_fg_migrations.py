import importlib.util
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from app.core.config import get_settings

ROOT=Path(__file__).resolve().parents[1]
def migration(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/'alembic/versions'/name)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module

class FGMigrationTests(unittest.TestCase):
    def test_actual_sqlite_upgrade_downgrade_preserves_base_rows(self):
        engine=sa.create_engine('sqlite:///:memory:')
        f=migration('20261206_console_retry.py');g=migration('20261207_dose_alerts.py');h=migration('20261208_care_notes.py')
        with engine.begin() as c:
            for table,cols in [('users','id TEXT PRIMARY KEY'),('patients','id TEXT PRIMARY KEY'),('scheduled_doses','id TEXT PRIMARY KEY'),
                ('support_tickets','id TEXT PRIMARY KEY,ticket_number INTEGER'),('support_user_replies','id TEXT PRIMARY KEY'),
                ('content_reports','id TEXT PRIMARY KEY'),('feature_usage_events','event_id TEXT PRIMARY KEY')]:
                c.execute(sa.text(f'CREATE TABLE {table} ({cols})'))
            c.execute(sa.text("INSERT INTO support_tickets(id) VALUES ('legacy')"))
            with Operations.context(MigrationContext.configure(c)):
                f.upgrade();g.upgrade();h.upgrade()
                self.assertIn('dose_alerts',sa.inspect(c).get_table_names())
                self.assertEqual(c.scalar(sa.text('SELECT console_state FROM support_tickets')),'pending')
                h.downgrade();g.downgrade();f.downgrade()
            self.assertEqual(c.scalar(sa.text('SELECT id FROM support_tickets')),'legacy')
            self.assertNotIn('console_state',{x['name'] for x in sa.inspect(c).get_columns('support_tickets')})
        engine.dispose()
    def test_postgres_sql_single_head_and_order(self):
        output=StringIO();config=Config(output_buffer=output);config.set_main_option('script_location',str(ROOT/'alembic'))
        scripts=ScriptDirectory.from_config(config)
        self.assertEqual(scripts.get_heads(),['caregiver_plan_20261213'])
        self.assertEqual(scripts.get_revision('console_retry_20261206').down_revision,'clinical_log_20261205')
        self.assertEqual(scripts.get_revision('dose_alerts_20261207').down_revision,'console_retry_20261206')
        settings=get_settings().model_copy(update={'database_url':'postgresql+asyncpg://fixture:fixture@localhost:1/offline','database_ssl':False})
        with patch('app.core.config.get_settings',return_value=settings):
            command.upgrade(config,'clinical_log_20261205:care_notes_20261208',sql=True)
            command.downgrade(config,'care_notes_20261208:clinical_log_20261205',sql=True)
        sql=output.getvalue()
        self.assertIn('uq_dose_alert_dose',sql)
        self.assertIn('RAISE EXCEPTION',sql)
        self.assertNotIn('ALTER TABLE users',sql)
