"""Tabla de suscripciones y vista app_reportes.admin_suscripciones.

La app todavía no cobra con Flow: la tabla existe con los datos que pide la
consola (plan, estado, fechas y resultado del último cobro) y nadie la escribe
aún. La vista la lee con los tipos ya acordados.
"""
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import JSON, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.database import Base
from app.models.patient import Patient
from app.models.subscription import Subscription
from app.models.user import User
from app.models.enums import RoleType

REVISION = "subscriptions_20261202"
PRIOR = "admin_report_views_20261201"


class SubscriptionMigrationTests(unittest.TestCase):
    def setUp(self):
        self.output = StringIO()
        self.config = Config(output_buffer=self.output)
        self.config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
        self.scripts = ScriptDirectory.from_config(self.config)

    def sql(self, run, span):
        settings = get_settings().model_copy(update={
            "database_url": "postgresql+asyncpg://localhost:1/offline_schema", "database_ssl": False})
        self.output.seek(0)
        self.output.truncate()
        with patch("app.core.config.get_settings", return_value=settings):
            run(self.config, span, sql=True)
        return " ".join(self.output.getvalue().split())

    def test_single_chain_on_top_of_the_published_views(self):
        self.assertEqual(len(self.scripts.get_heads()), 1)
        self.assertEqual(self.scripts.get_revision(REVISION).down_revision, PRIOR)

    def test_table_has_the_agreed_columns_and_rules(self):
        sql = self.sql(command.upgrade, f"{PRIOR}:{REVISION}")
        table = re.search(r"CREATE TABLE subscriptions \((.*?)\); ", sql)
        self.assertIsNotNone(table)
        for column in ("id UUID NOT NULL", "user_id UUID NOT NULL", "plan_code VARCHAR(16) NOT NULL",
                       "status VARCHAR(16) NOT NULL", "started_at TIMESTAMP WITH TIME ZONE NOT NULL",
                       "cancelled_at TIMESTAMP WITH TIME ZONE", "last_charge_status VARCHAR(16)",
                       "last_charge_at TIMESTAMP WITH TIME ZONE"):
            self.assertIn(column, table.group(1))
        self.assertIn("plan_code IN ('free', 'gold', 'platinum', 'provider')", sql)
        self.assertIn("status IN ('active', 'cancelled', 'unpaid')", sql)
        self.assertIn("last_charge_status IN ('paid', 'rejected', 'pending')", sql)
        self.assertIn("REFERENCES users (id) ON DELETE CASCADE", sql)
        self.assertIn("WHERE status IN ('active', 'unpaid')", sql)

    def test_view_reads_the_table_with_the_agreed_types_and_keeps_its_grants(self):
        sql = self.sql(command.upgrade, f"{PRIOR}:{REVISION}")
        view = re.search(r"CREATE OR REPLACE VIEW app_reportes\.admin_suscripciones AS SELECT (.*?) FROM subscriptions", sql)
        self.assertIsNotNone(view)
        self.assertEqual([part.strip() for part in view.group(1).split(",")], [
            "id AS subscription_id", "user_id", "plan_code::text AS plan_code", "status::text AS status",
            "started_at", "cancelled_at", "last_charge_status::text AS last_charge_status", "last_charge_at"])
        self.assertNotIn("GRANT", sql)
        self.assertNotIn("CREATE ROLE", sql)
        for private in ("email", "full_name", "phone", "password"):
            self.assertNotIn(private, sql)

    def test_downgrade_is_blocked_with_data_and_restores_the_empty_view(self):
        sql = self.sql(command.downgrade, f"{REVISION}:{PRIOR}")
        self.assertIn("RAISE EXCEPTION", sql)
        self.assertIn("DROP TABLE subscriptions", sql)
        self.assertLess(sql.index("RAISE EXCEPTION"), sql.index("DROP TABLE subscriptions"))
        self.assertIn("CREATE OR REPLACE VIEW app_reportes.admin_suscripciones", sql)
        self.assertNotIn("CASCADE", sql)


class SubscriptionTableTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for key in ("conditions", "extra"):
            column = Patient.__table__.c[key]
            self.addCleanup(setattr, column, "type", column.type)
            column.type = JSON()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(self.engine.dispose)

        @event.listens_for(self.engine.sync_engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.now = datetime.now(timezone.utc)
        async with self.sessions() as db:
            self.user = User(id=uuid4(), full_name="Cuenta ficticia", email="suscripcion@example.com",
                             password_hash="fixture", profile_role=RoleType.FAMILY, email_verified=True)
            db.add(self.user)
            await db.commit()

    def row(self, **changes):
        values = dict(user_id=self.user.id, plan_code="gold", status="active", started_at=self.now)
        values.update(changes)
        return Subscription(**values)

    async def save(self, *rows):
        async with self.sessions() as db:
            db.add_all(rows)
            await db.commit()

    async def test_stores_plan_state_dates_and_last_flow_charge(self):
        paid = self.now - timedelta(days=1)
        await self.save(self.row(last_charge_status="paid", last_charge_at=paid))
        async with self.sessions() as db:
            found = (await db.scalars(select(Subscription))).one()
        self.assertEqual((found.plan_code, found.status, found.last_charge_status), ("gold", "active", "paid"))
        self.assertIsNone(found.cancelled_at)
        self.assertIsNotNone(found.created_at)

    async def test_rejects_unknown_plan_state_and_charge_result(self):
        for changes in ({"plan_code": "diamond"}, {"status": "paused"},
                        {"last_charge_status": "refunded", "last_charge_at": self.now}):
            with self.subTest(changes=changes), self.assertRaises(IntegrityError):
                await self.save(self.row(**changes))

    async def test_a_cancelled_subscription_needs_its_cancellation_date(self):
        with self.assertRaises(IntegrityError):
            await self.save(self.row(status="cancelled"))
        await self.save(self.row(status="cancelled", cancelled_at=self.now + timedelta(days=1)))

    async def test_charge_result_and_date_go_together(self):
        for changes in ({"last_charge_status": "paid"}, {"last_charge_at": self.now}):
            with self.subTest(changes=changes), self.assertRaises(IntegrityError):
                await self.save(self.row(**changes))

    async def test_one_open_subscription_per_account_but_history_is_kept(self):
        await self.save(self.row(status="cancelled", cancelled_at=self.now + timedelta(days=1)),
                        self.row(plan_code="platinum"))
        with self.assertRaises(IntegrityError):
            await self.save(self.row(plan_code="provider", status="unpaid"))

    async def test_deleting_the_account_deletes_its_subscriptions(self):
        await self.save(self.row())
        async with self.sessions() as db:
            await db.delete(await db.get(User, self.user.id))
            await db.commit()
        async with self.sessions() as db:
            self.assertEqual((await db.scalars(select(Subscription))).all(), [])


if __name__ == "__main__":
    unittest.main()
