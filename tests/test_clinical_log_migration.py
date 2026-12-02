from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import patch
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.core.config import get_settings


class ClinicalLogMigrationTests(unittest.TestCase):
    def test_head_defaults_constraints_and_safe_reversal(self):
        output = StringIO()
        config = Config(output_buffer=output)
        config.set_main_option('script_location',str(Path(__file__).resolve().parents[1]/'alembic'))
        scripts = ScriptDirectory.from_config(config)
        self.assertEqual(scripts.get_heads(),['caregiver_plan_20261213'])
        settings=get_settings().model_copy(update={'database_url':'postgresql+asyncpg://localhost:1/offline_schema','database_ssl':False})
        with patch('app.core.config.get_settings',return_value=settings):
            command.upgrade(config,'photo_categories_20261204:clinical_log_20261205',sql=True)
            command.downgrade(config,'clinical_log_20261205:photo_categories_20261204',sql=True)
        sql=output.getvalue()
        self.assertIn("DEFAULT 'control' NOT NULL",sql)
        self.assertIn('ON DELETE CASCADE',sql)
        self.assertIn('uq_attachment_client',sql)
        self.assertLess(sql.index('RAISE EXCEPTION'),sql.index('DROP TABLE control_attachments'))
        for column in ['users.id','users.profile_role','users.created_at']:
            self.assertNotIn('ALTER TABLE '+column,sql)
