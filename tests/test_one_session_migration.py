from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_session_reason_upgrade_and_downgrade_preserve_existing_rows():
    path = Path(__file__).resolve().parents[1] / 'alembic/versions/20261216_one_session.py'
    spec = spec_from_file_location('one_session_migration', path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = sa.create_engine('sqlite://')
    with engine.begin() as connection:
        connection.exec_driver_sql('CREATE TABLE refresh_sessions (id INTEGER PRIMARY KEY)')
        connection.exec_driver_sql('INSERT INTO refresh_sessions (id) VALUES (1)')
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            assert connection.exec_driver_sql('SELECT superseded FROM refresh_sessions').scalar() == 0
            migration.downgrade()
        assert connection.exec_driver_sql('SELECT id FROM refresh_sessions').scalar() == 1
        assert [column['name'] for column in sa.inspect(connection).get_columns('refresh_sessions')] == ['id']
    engine.dispose()
