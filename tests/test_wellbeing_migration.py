import unittest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
import test_fg_migrations as shared


class WellbeingMigrationTests(unittest.TestCase):
    def test_view_is_reversible_and_keeps_messages(self):
        engine=sa.create_engine('sqlite:///:memory:')
        module=shared.migration('20261210_daily_wellbeing.py')
        with engine.begin() as c:
            c.execute(sa.text('CREATE TABLE circle_messages (id TEXT, patient_id TEXT, created_at TIMESTAMP, text TEXT, author_role TEXT)'))
            c.execute(sa.text("INSERT INTO circle_messages VALUES ('id','patient',CURRENT_TIMESTAMP,'Hoy me siento bien. Dolor: leve.','elder')"))
            with Operations.context(MigrationContext.configure(c)):
                module.upgrade()
                self.assertEqual(c.scalar(sa.text('SELECT mood FROM daily_checkins')),'bien')
                module.downgrade()
            self.assertEqual(c.scalar(sa.text('SELECT COUNT(*) FROM circle_messages')),1)
        engine.dispose()
