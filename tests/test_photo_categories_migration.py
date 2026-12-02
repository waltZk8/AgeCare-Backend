from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import patch
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.core.config import get_settings


class PhotoCategoryMigrationTests(unittest.TestCase):
    def test_single_head_reversible_ddl_preserves_images(self):
        output = StringIO()
        config = Config(output_buffer=output)
        config.set_main_option('script_location', str(Path(__file__).resolve().parents[1] / 'alembic'))
        scripts = ScriptDirectory.from_config(config)
        head = 'photo_categories_20261204'
        prior = 'help_response_20261203'
        self.assertEqual(scripts.get_heads(), ['caregiver_plan_20261213'])
        self.assertEqual(scripts.get_revision(head).down_revision, prior)
        settings = get_settings().model_copy(update={'database_url': 'postgresql+asyncpg://localhost:1/offline_schema', 'database_ssl': False})
        with patch('app.core.config.get_settings', return_value=settings):
            command.upgrade(config, f'{prior}:{head}', sql=True)
            command.downgrade(config, f'{head}:{prior}', sql=True)
        sql = ' '.join(output.getvalue().split())
        self.assertIn("DEFAULT 'general' NOT NULL", sql)
        self.assertIn('REFERENCES care_controls (id) ON DELETE SET NULL', sql)
        self.assertIn('CONSTRAINT ck_photo_control_category CHECK', sql)
        self.assertIn('DROP COLUMN category', sql)
        self.assertNotIn('DROP TABLE circle_photos', sql)
        self.assertNotIn('DELETE FROM circle_photos', sql)
        self.assertNotIn('DROP COLUMN image', sql)
