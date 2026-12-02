"""Private reports use the signed-in identity and require visibility of the target."""
import unittest
from datetime import date, datetime, timezone
from uuid import uuid4
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

import httpx
from console_delivery_fixtures import DeliveryAwareTransport
from sqlalchemy import JSON, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.main import app
from app.models.circle import CircleMessage
from app.models.content_report import ContentReport
from app.models.enums import RoleType
from app.models.marketplace import CaregiverListing
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.shared_care import CirclePhoto
from app.models.user import User


class ReportTests(unittest.IsolatedAsyncioTestCase):
    path = "/api/v1/moderation/reports"

    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        delivery_session_patch = patch("app.core.database.AsyncSessionLocal", self.sessions)
        delivery_session_patch.start()
        self.addCleanup(delivery_session_patch.stop)
        columns = [Patient.__table__.c.conditions, Patient.__table__.c.extra]
        for column in columns:
            self.addCleanup(setattr, column, "type", column.type)
            column.type = JSON()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async def database():
            async with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = database
        self.client = httpx.AsyncClient(transport=DeliveryAwareTransport(app=app), base_url="http://testserver")
        self.family, self.caregiver = [
            User(id=uuid4(), full_name="Prueba", email=f"{role.value}@example.invalid",
                 profile_role=role, password_hash="fixture", email_verified=True)
            for role in (RoleType.FAMILY, RoleType.CAREGIVER)
        ]
        self.message = uuid4()
        self.photo = uuid4()
        patient = Patient(id=uuid4(), full_name="Prueba", birth_date=date(1970, 1, 1))
        async with self.sessions() as db:
            self.patient_id = patient.id
            db.add_all([CirclePhoto(id=self.photo, author_id=self.family.id, patient_id=patient.id,
                                    caption="Foto ficticia", image=b"fixture"), self.family, self.caregiver, patient,
                        PatientMember(patient_id=patient.id, user_id=self.family.id, role=RoleType.FAMILY),
                        CircleMessage(id=self.message, author_id=self.family.id, patient_id=patient.id,
                                      author_role=RoleType.FAMILY, text="Ficticio"),
                        CaregiverListing(user_id=self.caregiver.id, display_name="Prueba", commune="Prueba",
                                         introduction="Prueba", services="Prueba", availability="Prueba",
                                         years_experience=1, published=True)])
            await db.commit()
        _hits.clear()

    async def asyncTearDown(self):
        _hits.clear()
        app.dependency_overrides.clear()
        await self.client.aclose()
        await self.engine.dispose()

    async def test_console_chat_message_uses_authorized_target(self):
        import json
        from pydantic import SecretStr
        from app.integrations.console_client import console

        sent = []
        def respond(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"created": False})
        settings = get_settings().model_copy(update=dict(console_integration_enabled=True,
            console_base_url="https://console.invalid", admin_integration_token=SecretStr(uuid4().hex)))
        app.dependency_overrides[get_current_user] = lambda: self.family
        with patch("app.integrations.console_client.get_settings", return_value=settings), \
                patch.object(console, "transport", httpx.MockTransport(respond)):
            for kind in ("message", "chat_message"):
                result = await self.client.post(self.path, json=dict(content_type=kind,
                    content_ref=str(self.message), reason="Prueba", is_safety_report=True))
                self.assertEqual(result.status_code, 201)
        expected = dict(item_type="chat_message", source_entity_id=str(self.message),
                        content_snapshot={"text": "Ficticio"}, author_user_id=str(self.family.id),
                        author_name=self.family.full_name, author_role="family",
                        reported_by_user_id=str(self.family.id), reported_by_name=self.family.full_name,
                        report_reason="Prueba", is_safety_report=True)
        self.assertEqual(sent, [expected, expected])
        with patch("app.integrations.console_client.get_settings", return_value=settings), \
                patch.object(console, "transport", httpx.MockTransport(respond)):
            for kind, ref, snapshot in (
                ("photo", self.photo, {"caption": "Foto ficticia"}),
                ("caregiver_profile", self.caregiver.id, {"display_name": "Prueba"}),
            ):
                result = await self.client.post(self.path, json=dict(content_type=kind, content_ref=str(ref),
                                                                     reason="Prueba"))
                self.assertEqual(result.status_code, 201)
                self.assertEqual(sent[-1]["content_snapshot"], snapshot)
            app.dependency_overrides[get_current_user] = lambda: self.caregiver
            forbidden = await self.client.post(self.path, json=dict(
                content_type="chat_message", content_ref=str(self.message), reason="Prueba"))
            self.assertEqual(forbidden.status_code, 404)
            self.assertEqual(len(sent), 4)

    async def test_access_and_minimal_receipt(self):
        data = dict(content_type="message", content_ref=str(self.message), reason="  Motivo ficticio  ")
        self.assertEqual((await self.client.post(self.path, json=data)).status_code, 401)
        app.dependency_overrides[get_current_user] = lambda: self.caregiver
        self.assertEqual((await self.client.post(self.path, json=data)).status_code, 404)
        app.dependency_overrides[get_current_user] = lambda: self.family
        for kind, ref in [("message", self.message), ("caregiver_profile", self.caregiver.id)]:
            data.update(content_type=kind, content_ref=str(ref))
            result = await self.client.post(self.path, json=data)
            self.assertEqual(result.status_code, 201)
            self.assertEqual(set(result.json()), {"id"})
        async with self.sessions() as db:
            reports = (await db.scalars(select(ContentReport))).all()
            self.assertEqual(len(reports), 2)
            for report in reports:
                self.assertEqual(report.reporter_user_id, self.family.id)
                self.assertEqual(report.reason, "Motivo ficticio")

    async def test_only_active_circle_and_published_news_can_be_reported(self):
        app.dependency_overrides[get_current_user] = lambda: self.family
        data = dict(content_type="photo", content_ref=str(self.photo), reason="Prueba")
        self.assertEqual((await self.client.post(self.path, json=data)).status_code, 201)
        news = str(uuid4())
        async with self.sessions() as db:
            patient = await db.get(Patient, self.patient_id)
            patient.archived_at = datetime.now(timezone.utc)
            await db.execute(text("CREATE TABLE news_items (id TEXT, status TEXT, is_test BOOLEAN)"))
            await db.execute(text("INSERT INTO news_items VALUES (:id, 'draft', false)"), {"id": news})
            await db.commit()
        self.assertEqual((await self.client.post(self.path, json=data)).status_code, 404)
        data.update(content_type="news", content_ref=news)
        self.assertEqual((await self.client.post(self.path, json=data)).status_code, 404)
        async with self.sessions() as db:
            await db.execute(text("UPDATE news_items SET status='published'"))
            await db.commit()
        self.assertEqual((await self.client.post(self.path, json=data)).status_code, 201)

    async def test_validation_and_rate_limit(self):
        app.dependency_overrides[get_current_user] = lambda: self.family
        data = dict(content_type="message", content_ref=str(self.message), reason="Prueba")
        for bad in [dict(reason=" "), dict(reason="x"*501), dict(content_type="unknown"),
                    dict(content_ref=""), dict(reporter_user_id=str(self.caregiver.id))]:
            self.assertEqual((await self.client.post(self.path, json=data | bad)).status_code, 422)
        for _ in range(8):
            self.assertEqual((await self.client.post(self.path, json=data)).status_code, 201)
        self.assertEqual((await self.client.post(self.path, json=data)).status_code, 429)

class SupportModerationMigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_compile_for_postgresql(self):
        root = Path(__file__).resolve().parents[1]
        output = StringIO()
        config = Config(output_buffer=output)
        config.set_main_option("script_location", str(root / "alembic"))
        revision = "support_moderation_20261123"
        prior = "elder_pairing_20261122"
        self.assertEqual(ScriptDirectory.from_config(config).get_revision(revision).down_revision, prior)
        settings = get_settings().model_copy(update={
            "database_url": "postgresql+asyncpg://localhost:1/offline_schema", "database_ssl": False,
        })
        with patch("app.core.config.get_settings", return_value=settings):
            command.upgrade(config, f"{prior}:{revision}", sql=True)
            command.downgrade(config, f"{revision}:{prior}", sql=True)
        sql = " ".join(output.getvalue().split())
        self.assertIn("DEFAULT 'other' NOT NULL", sql)
        self.assertIn("CONSTRAINT ck_support_category CHECK", sql)
        self.assertIn("CONSTRAINT ck_report_content_type CHECK", sql)
        self.assertIn("FOREIGN KEY(reporter_user_id) REFERENCES users (id)", sql)
        self.assertLess(sql.index("RAISE EXCEPTION"), sql.index("DROP TABLE content_reports"))
