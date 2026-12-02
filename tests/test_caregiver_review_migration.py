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


class CaregiverReviewMigrationTests(unittest.TestCase):
    def test_real_sqlite_upgrade_reverse_preserves_existing_reports(self):
        engine=sa.create_engine('sqlite:///:memory:')
        migration=shared.migration('20261211_caregiver_reviews.py')
        with engine.begin() as c:
            c.execute(sa.text('CREATE TABLE users (id TEXT PRIMARY KEY)'))
            c.execute(sa.text('CREATE TABLE caregiver_listings (user_id TEXT PRIMARY KEY)'))
            c.execute(sa.text("CREATE TABLE content_reports (id TEXT PRIMARY KEY,content_type TEXT NOT NULL,reason TEXT,CONSTRAINT ck_report_content_type CHECK(content_type IN ('caregiver_profile','message','photo','news')))"))
            c.execute(sa.text("INSERT INTO content_reports VALUES ('legacy','news','Keep this report')"))
            with Operations.context(MigrationContext.configure(c)):
                migration.upgrade()
                self.assertIn('caregiver_reviews',sa.inspect(c).get_table_names())
                self.assertIn("'review'",sa.inspect(c).get_check_constraints('content_reports')[0]['sqltext'])
                migration.downgrade()
            self.assertEqual(c.execute(sa.text('SELECT * FROM content_reports')).one(),('legacy','news','Keep this report'))
            self.assertNotIn('caregiver_reviews',sa.inspect(c).get_table_names())
        engine.dispose()

    def test_guard_refuses_to_lose_review_reports(self):
        engine=sa.create_engine('sqlite:///:memory:')
        migration=shared.migration('20261211_caregiver_reviews.py')
        with engine.begin() as c:
            c.execute(sa.text('CREATE TABLE caregiver_reviews (id TEXT PRIMARY KEY)'))
            c.execute(sa.text('CREATE TABLE content_reports (content_type TEXT)'))
            c.execute(sa.text("INSERT INTO content_reports VALUES ('review')"))
            with Operations.context(MigrationContext.configure(c)):
                with self.assertRaises(RuntimeError):migration.downgrade()
            self.assertEqual(c.scalar(sa.text('SELECT COUNT(*) FROM content_reports')),1)
        engine.dispose()

    def test_postgres_sql_one_head_and_parent(self):
        output=StringIO();cfg=Config(output_buffer=output);cfg.set_main_option('script_location',str(shared.ROOT/'alembic'))
        scripts=ScriptDirectory.from_config(cfg)
        self.assertEqual(scripts.get_heads(),['caregiver_plan_20261213'])
        self.assertEqual(scripts.get_revision('caregiver_reviews_20261211').down_revision,'daily_wellbeing_20261210')
        settings=get_settings().model_copy(update={'database_url':'postgresql+asyncpg://fixture:fixture@localhost:1/offline','database_ssl':False})
        with patch('app.core.config.get_settings',return_value=settings):
            command.upgrade(cfg,'daily_wellbeing_20261210:caregiver_reviews_20261211',sql=True)
            command.downgrade(cfg,'caregiver_reviews_20261211:daily_wellbeing_20261210',sql=True)
        sql=output.getvalue();self.assertIn('uq_caregiver_review_author',sql);self.assertIn('RAISE EXCEPTION',sql)
        self.assertNotIn('DELETE FROM',sql)
