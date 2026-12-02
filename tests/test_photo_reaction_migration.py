import unittest
from io import StringIO
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic import command
from unittest.mock import patch
from app.core.config import get_settings
import test_fg_migrations as shared
class PhotoReactionMigrationTests(unittest.TestCase):
    def test_sqlite_upgrade_downgrade_and_preserve(self):
        engine=sa.create_engine('sqlite:///:memory:')
        migration=shared.migration('20261212_photo_reactions.py')
        with engine.begin() as c:
            c.execute(sa.text('CREATE TABLE users(id TEXT PRIMARY KEY)'));c.execute(sa.text('CREATE TABLE circle_photos(id TEXT PRIMARY KEY)'))
            with Operations.context(MigrationContext.configure(c)):
                migration.upgrade(); self.assertIn('photo_reactions',sa.inspect(c).get_table_names()); migration.downgrade(); migration.upgrade()
                c.execute(sa.text("INSERT INTO photo_reactions VALUES ('p','u',false)"))
                with self.assertRaises(RuntimeError):migration.downgrade()
        engine.dispose()
    def test_postgres_head_and_sql(self):
        out=StringIO();cfg=Config(output_buffer=out);cfg.set_main_option('script_location',str(shared.ROOT/'alembic'))
        self.assertEqual(ScriptDirectory.from_config(cfg).get_heads(),['caregiver_plan_20261213'])
        settings=get_settings().model_copy(update={'database_url':'postgresql+asyncpg://fixture:fixture@localhost:1/offline','database_ssl':False})
        with patch('app.core.config.get_settings',return_value=settings):
            command.upgrade(cfg,'caregiver_reviews_20261211:photo_reactions_20261212',sql=True)
            command.downgrade(cfg,'photo_reactions_20261212:caregiver_reviews_20261211',sql=True)
        self.assertIn('PRIMARY KEY (photo_id, user_id)',out.getvalue());self.assertIn('RAISE EXCEPTION',out.getvalue())
