import unittest
from io import StringIO
from unittest.mock import patch
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from app.core.config import get_settings
import test_fg_migrations as shared


class ClinicalAlertMigrationTests(unittest.TestCase):
    def test_sqlite_upgrade_reverse_preserves_legacy_dose_alert(self):
        engine=sa.create_engine('sqlite:///:memory:')
        g=shared.migration('20261207_dose_alerts.py')
        i=shared.migration('20261209_vital_alerts.py')
        with engine.begin() as c:
            for table in ('users','patients','scheduled_doses','help_alerts'):
                c.execute(sa.text(f'CREATE TABLE {table} (id TEXT PRIMARY KEY)'))
            c.execute(sa.text("CREATE TABLE vital_readings (id TEXT PRIMARY KEY, source TEXT CONSTRAINT ck_vital_source CHECK (source IN ('simulator','wearable')))"))
            with Operations.context(MigrationContext.configure(c)):
                g.upgrade()
                c.execute(sa.text("INSERT INTO dose_alerts (id,patient_id,dose_id) VALUES ('alert','patient','dose')"))
                i.upgrade()
                self.assertEqual(c.scalar(sa.text('SELECT kind FROM dose_alerts')),'dose')
                i.downgrade()
            self.assertEqual(c.scalar(sa.text('SELECT dose_id FROM dose_alerts')),'dose')
        engine.dispose()

    def test_postgres_sql_chain_and_guards(self):
        output=StringIO();config=Config(output_buffer=output)
        config.set_main_option('script_location',str(shared.ROOT/'alembic'))
        script=ScriptDirectory.from_config(config)
        self.assertEqual(script.get_heads(),['caregiver_plan_20261213'])
        self.assertEqual(script.get_revision('vital_alerts_20261209').down_revision,'care_notes_20261208')
        settings=get_settings().model_copy(update={'database_url':'postgresql+asyncpg://fixture:fixture@localhost:1/offline','database_ssl':False})
        with patch('app.core.config.get_settings',return_value=settings):
            command.upgrade(config,'care_notes_20261208:vital_alerts_20261209',sql=True)
            command.downgrade(config,'vital_alerts_20261209:care_notes_20261208',sql=True)
        sql=output.getvalue()
        self.assertIn('uq_dose_alert_event',sql)
        self.assertIn('RAISE EXCEPTION',sql)
        self.assertNotIn('DELETE FROM',sql)
