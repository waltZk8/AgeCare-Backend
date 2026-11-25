import json
import unittest
from datetime import date, datetime, timedelta, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
from pydantic import SecretStr
from sqlalchemy import JSON, create_engine, func, inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token
from app.features import fcm
from app.features.routine import SANTIAGO
from app.main import app
from app.models.enums import RoleType
from app.models.mobile_notices import DeviceToken, HelpAlert
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.product import RefreshSession
from app.models.shared_care import CareControl
from app.models.user import User


class SenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_oauth_url_cache_one_retry_and_private_payload(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        oauth, messages = [], []

        async def transport(request):
            if str(request.url) == fcm.TOKEN_URL:
                from urllib.parse import parse_qs
                assertion = parse_qs(request.content.decode())["assertion"][0]
                oauth.append(jwt.decode(assertion, key.public_key(),
                                        algorithms=["RS256"], audience=fcm.TOKEN_URL))
                return httpx.Response(200, json={"access_token": f"fixture-{len(oauth)}", "expires_in": 3600})
            self.assertEqual(str(request.url), "https://fcm.googleapis.com/v1/projects/synthetic-qa/messages:send")
            messages.append(json.loads(request.content)["message"])
            return httpx.Response(401 if len(messages) == 1 else 200, json={})

        sender = fcm.FcmSender("synthetic-qa", "service@example.invalid", key)
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), trust_env=False) as client:
            self.assertEqual(await sender.send(client, "synthetic-token", "help"), "accepted")
            self.assertEqual(await sender.send(client, "synthetic-token", "activity_done"), "accepted")
            self.assertEqual(await sender.send(client, "synthetic-token", "update"), "accepted")
        self.assertEqual(len(oauth), 2)
        self.assertEqual(oauth[0]["scope"], fcm.SCOPE)
        self.assertEqual(len(messages), 4)
        self.assertEqual(messages[0]["data"], {"category": "help"})
        self.assertEqual(set(messages[0]["notification"]), {"title", "body"})
        for message in messages:
            self.assertEqual(message["android"]["priority"], "HIGH")
            self.assertEqual(message["android"]["ttl"], "3600s")
        self.assertEqual(messages[0]["android"]["notification"],
                         {"channel_id": fcm.HELP_CHANNEL, "visibility": "PRIVATE"})

    def test_invalid_configuration_is_disabled_without_logging_values(self):
        fcm.get_sender.cache_clear()
        self.addCleanup(fcm.get_sender.cache_clear)
        with patch.object(fcm, "get_settings", return_value=SimpleNamespace(
                fcm_service_account_json=SecretStr('{"project_id":"synthetic-qa","private_key":"fixture"}'))):
            with self.assertLogs("agecare.fcm") as logs:
                self.assertIsNone(fcm.get_sender())
        self.assertEqual(logs.output, ["WARNING:agecare.fcm:fcm_configuration_invalid"])


class MobileNoticeApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _hits.clear()
        self.addCleanup(_hits.clear)
        async_engine = create_async_engine("sqlite+aiosqlite://", hide_parameters=True)
        self.addAsyncCleanup(async_engine.dispose)
        self.enterContext(patch.object(Patient.__table__.c.conditions, "type", JSON()))
        self.enterContext(patch.object(Patient.__table__.c.extra, "type", JSON()))
        async with async_engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(async_engine, expire_on_commit=False)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
        self.addAsyncCleanup(self.client.aclose)

        async def database():
            async with self.sessions() as db:
                yield db

        self.enterContext(patch.dict(app.dependency_overrides, {get_db: database}))
        self.users, self.families = {}, {}
        self.now = datetime.now(timezone.utc)
        async with self.sessions() as db:
            self.patient = Patient(id=uuid4(), full_name="Persona QA", birth_date=date(1950, 1, 1), conditions=[])
            db.add(self.patient)
            for role in ("elder", "family", "caregiver", "doctor", "outsider"):
                user = User(id=uuid4(), full_name="Cuenta QA", email=f"{role}@example.invalid",
                            password_hash="only-a-fixture", email_verified=True,
                            profile_role=RoleType(role if role != "outsider" else "family"))
                db.add(user)
                self.users[role] = user.id
                self.families[role] = uuid4()
            await db.flush()
            for role, user_id in self.users.items():
                db.add(RefreshSession(family_id=self.families[role], user_id=user_id,
                                      token_hash=uuid4().hex, expires_at=self.now + timedelta(days=1)))
                if role != "outsider":
                    db.add(PatientMember(patient_id=self.patient.id, user_id=user_id,
                                         role=RoleType(role), is_owner=role == "family"))
            await db.commit()
        self.path = f"/api/v1/patients/{self.patient.id}"

    def headers(self, role):
        return {"Authorization": "Bearer " + create_access_token(self.users[role], self.families[role])}

    async def api(self, method, path, role, **kwargs):
        return await self.client.request(method, path, headers=self.headers(role), **kwargs)

    async def test_devices_limit_transfer_and_delete_for_current_session(self):
        prefix = "/api/v1/notifications/push"
        with patch("app.features.push.get_sender", return_value=None):
            config = await self.api("GET", prefix + "/config", "family")
            self.assertEqual(set(config.json()), {"enabled", "public_key", "mobile_enabled"})
            self.assertFalse(config.json()["mobile_enabled"])
        with patch("app.features.push.get_sender", return_value=object()):
            for i in range(6):
                response = await self.api("POST", prefix + "/devices", "family",
                                          json={"token": f"fictitious-device-{i}", "platform": "android"})
                self.assertEqual(response.status_code, 200)
            async with self.sessions() as db:
                self.assertEqual(await db.scalar(select(func.count()).select_from(DeviceToken)), 5)
                self.assertIsNone(await db.scalar(select(DeviceToken).where(DeviceToken.token == "fictitious-device-0")))
            moved = await self.api("POST", prefix + "/devices", "caregiver",
                                   json={"token": "fictitious-device-5", "platform": "android"})
            self.assertEqual(moved.status_code, 200)
        self.assertEqual((await self.api("DELETE", prefix + "/devices", "family")).status_code, 204)
        async with self.sessions() as db:
            row = await db.scalar(select(DeviceToken))
            self.assertEqual(row.user_id, self.users["caregiver"])
            self.assertEqual(row.family_id, self.families["caregiver"])

    async def test_help_retry_permission_feed_and_rate_limit(self):
        sender = AsyncMock(side_effect=[0, 2, 0, 0])
        url = self.path + "/help-alerts"
        data = {"client_id": str(uuid4())}
        with patch("app.features.help_alerts.deliver_mobile", sender):
            for role in ("family", "caregiver", "doctor", "outsider"):
                self.assertEqual((await self.api("POST", url, role, json=data)).status_code, 403)
            for expected in (0, 2, 2):
                response = await self.api("POST", url, "elder", json=data)
                self.assertEqual(response.json(), {"recipients": 2, "devices_accepted": expected})
            self.assertEqual(sender.await_count, 2)
            self.assertEqual(set(sender.await_args.args[1]), {self.users["family"], self.users["caregiver"]})
            for expected in (200, 200, 429):
                response = await self.api("POST", url, "elder", json={"client_id": str(uuid4())})
                self.assertEqual(response.status_code, expected)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(HelpAlert)), 3)
        for role in ("family", "caregiver", "doctor", "elder"):
            inbox = (await self.api("GET", "/api/v1/notifications", role)).json()["items"]
            alerts = [item for item in inbox if item["key"].startswith("help:")]
            self.assertEqual(len(alerts), 3 if role in ("family", "caregiver") else 0)
            self.assertTrue(all(item["view"] == "chat" for item in alerts))
        # Las repeticiones del mismo UUID también consumen el límite de intentos.
        for _ in range(6):
            self.assertEqual((await self.api("POST", url, "elder", json=data)).status_code, 200)
        self.assertEqual((await self.api("POST", url, "elder", json=data)).status_code, 429)

    async def test_done_activity_and_santiago_reminder(self):
        tomorrow = self.now.astimezone(SANTIAGO).date() + timedelta(days=1)
        async with self.sessions() as db:
            db.add(CareControl(patient_id=self.patient.id, author_id=self.users["family"],
                               control_date=tomorrow, notes="Nota ficticia"))
            await db.commit()
        created = await self.api("POST", self.path + "/activities", "family", json={
            "client_id": str(uuid4()), "title": "Paseo QA", "activity_date": tomorrow.isoformat(),
            "activity_time": "10:00",
        })
        activity_id = created.json()["activity_id"]
        times = (await self.api("GET", self.path + "/reminders", "elder")).json()["times"]
        self.assertEqual([datetime.fromisoformat(value).astimezone(SANTIAGO).hour for value in times], [9, 10])
        status = self.path + f"/activities/{activity_id}/status"
        with patch("app.features.routine.notify_members", new_callable=AsyncMock) as notify:
            await self.api("PATCH", status, "elder", json={"status": "done", "version": 1})
            self.assertEqual(notify.await_args.args[-1], "activity_done")
            for role in ("family", "caregiver", "doctor", "elder"):
                inbox = (await self.api("GET", "/api/v1/notifications", role)).json()["items"]
                self.assertEqual(any(item["key"] == f"done:{activity_id}:2" for item in inbox),
                                 role in ("family", "caregiver"))
            await self.api("PATCH", status, "elder", json={"status": "pending", "version": 2})
            self.assertEqual(notify.await_args.args[-1], "update")


def test_mobile_migration_cycles_from_declared_predecessor():
    path = Path(__file__).resolve().parents[1] / "alembic/versions/20261201_mobile_notices.py"
    spec = importlib.util.spec_from_file_location("mobile_notices_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.down_revision == "news_emoji_20261130"
    with create_engine("sqlite://").begin() as db:
        db.execute(text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
        db.execute(text("CREATE TABLE patients (id CHAR(32) PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(db)):
            migration.upgrade()
            assert inspect(db).has_table("device_tokens")
            assert inspect(db).has_table("help_alerts")
            migration.downgrade()
            assert not inspect(db).has_table("device_tokens")
            migration.upgrade()
            assert inspect(db).has_table("help_alerts")
