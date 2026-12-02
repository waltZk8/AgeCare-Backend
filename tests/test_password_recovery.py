"""Contrato móvil con cuentas ficticias, SQLite y transporte de correo sustituido."""
import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import JSON, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token, hash_password
from app.features.auth import password_recovery as recovery
from app.main import app
from app.models.password_reset import PasswordResetCode
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.product import PushSubscription, RefreshSession
from app.models.mobile_notices import DeviceToken, ReminderSyncCredential
from app.models.user import User


class PasswordRecoveryTests(unittest.IsolatedAsyncioTestCase):
    old = "Anterior123"
    new = "Renovada456"
    email = "familia@example.com"

    async def asyncSetUp(self):
        _hits.clear()
        self.addCleanup(_hits.clear)
        engine = create_async_engine("sqlite+aiosqlite://", hide_parameters=True)
        self.addAsyncCleanup(engine.dispose)
        tables = [model.__table__ for model in (User, Patient, PatientMember, RefreshSession, PushSubscription, DeviceToken, ReminderSyncCredential, PasswordResetCode)]
        async with engine.begin() as conn:
            with (patch.object(Patient.__table__.c.conditions, "type", JSON()),
                  patch.object(Patient.__table__.c.extra, "type", JSON())):
                await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def database():
            async with self.sessions() as db:
                yield db

        self.enterContext(patch.dict(app.dependency_overrides, {get_db: database}))
        self.enterContext(patch.object(recovery, "AsyncSessionLocal", self.sessions))
        settings = get_settings().model_copy(update={"email_enabled": True, "email_from": "qa@example.com"})
        settings.brevo_api_key = SecretStr("ficticia")
        self.settings = settings
        self.enterContext(patch.object(recovery, "get_settings", return_value=settings))
        self.mail = self.enterContext(patch.object(recovery, "post_transactional_email", new_callable=AsyncMock))
        self.mail.return_value = httpx.Response(201)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver")
        self.addAsyncCleanup(self.client.aclose)
        self.user = User(id=uuid4(), email=self.email, full_name="Familia QA",
                         password_hash=hash_password(self.old), email_verified=True)
        async with self.sessions() as db:
            db.add(self.user)
            await db.commit()

    async def post(self, path, **body):
        return await self.client.post("/api/v1/auth/" + path, json=body, headers={"X-Request-ID": "qa"})

    async def request(self, email=None):
        return await self.post("password/recovery", email=email or self.email)

    def token(self):
        message = self.mail.await_args.args[1]
        self.assertEqual(message["to"], [{"email": self.email}])
        self.assertIn("15 minutos", message["textContent"])
        self.assertNotIn("/conectado", message["textContent"])
        self.assertNotIn("versión web", message["textContent"].casefold())
        return re.search(r"^([A-Za-z0-9_-]{32,128})$", message["textContent"], re.M)[1]

    async def reset(self, token, password=None):
        return await self.post("password/reset", reset_token=token, new_password=password or self.new)

    async def test_eligibility_and_indistinguishable_response(self):
        valid = await self.request(self.email.upper())
        self.assertEqual((valid.status_code, valid.content), (204, b""))
        assisted = "elder-" + uuid4().hex + "@assisted.agecare.invalid"
        async with self.sessions() as db:
            for email, kind, verified in [(assisted, "assisted", True), ("pending@example.com", "standard", False),
                                          ("assisted@example.com", "assisted", True),
                                          ("other@assisted.agecare.invalid", "standard", True)]:
                db.add(User(email=email, account_kind=kind, email_verified=verified,
                            full_name="QA", password_hash=self.user.password_hash))
            await db.commit()
        for email in (assisted, "assisted@example.com", "other@assisted.agecare.invalid",
                      "pending@example.com", "missing@example.com"):
            result = await self.request(email)
            self.assertEqual((result.status_code, result.content), (valid.status_code, valid.content))
        self.mail.assert_awaited_once()

    async def test_reset_revokes_all_sessions_and_updates_login(self):
        sessions = []
        for _ in range(2):
            self.client.cookies.clear()
            login = await self.post("login", email=self.email, password=self.old)
            self.assertEqual(login.status_code, 200)
            session = login.json()
            issued = await self.client.post("/api/v1/reminder-sync/credential",
                headers={"Authorization": "Bearer " + session["access_token"]})
            self.assertEqual(issued.status_code, 200)
            sessions.append({**session, "sync": issued.json()["token"]})
        await self.request()
        token = self.token()
        async with self.sessions() as db:
            record = (await db.scalars(select(PasswordResetCode))).one()
            self.assertEqual(record.code_hash, recovery.digest(self.email, token))
            self.assertEqual(record.selector_hash, recovery.digest("selector", token[:16]))
            self.assertNotIn(token, str(vars(record)))
            self.assertEqual(record.expires_at - record.created_at, timedelta(minutes=15))
        self.assertEqual((await self.reset(token)).status_code, 204)
        for session in sessions:
            self.assertEqual((await self.post("refresh", refresh_token=session["refresh_token"])).status_code, 401)
            self.assertEqual((await self.client.post("/api/v1/reminder-sync/calendar",
                headers={"Authorization": "Bearer " + session["sync"]},
                json={"circles": [{"id": str(self.user.id)}]})).status_code, 401)
        for access in [s["access_token"] for s in sessions] + [create_access_token(self.user.id)]:
            response = await self.client.get("/api/v1/users/me", headers={"Authorization": "Bearer " + access})
            self.assertEqual(response.status_code, 401)
        self.assertEqual((await self.post("login", email=self.email, password=self.old)).status_code, 401)
        self.assertEqual((await self.post("login", email=self.email, password=self.new)).status_code, 200)
        self.assertEqual((await self.reset(token)).status_code, 400)

    async def test_invalid_expired_replaced_and_used_same_error(self):
        await self.request()
        first = self.token()
        await self.request()
        second = self.token()
        baseline = await self.reset(first)
        self.assertEqual(baseline.status_code, 400)
        self.assertEqual((await self.reset("unknown")).json(), baseline.json())
        self.assertEqual((await self.reset(second)).status_code, 204)
        self.assertEqual((await self.reset(second)).json(), baseline.json())
        await self.request()
        async with self.sessions() as db:
            await db.execute(update(PasswordResetCode).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
            await db.commit()
        expired = await self.reset(self.token())
        self.assertEqual((expired.status_code, expired.json()), (400, baseline.json()))

    async def test_attempt_budget_and_password_policy(self):
        await self.request()
        token = self.token()
        for weak in ("abc1", "abcdefgh", "12345678", "A1" * 65):
            result = await self.reset(token, weak)
            self.assertEqual(result.status_code, 422)
            self.assertNotIn(weak, result.text)
        for _ in range(5):
            result = await self.reset(token[:16] + "wrong-proof")
            self.assertEqual(result.status_code, 400)
        self.assertEqual((await self.reset(token)).json(), result.json())
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(PasswordResetCode.attempts)), 5)

    async def test_limits_by_email_ip_and_persistent_daily_quota(self):
        for _ in range(4):
            self.assertEqual((await self.request(self.email.upper())).status_code, 204)
        self.assertEqual(self.mail.await_count, 3)
        for i in range(6):
            await self.request(f"absent{i}@example.com")
        self.assertEqual((await self.request()).status_code, 429)
        _hits.clear()  # Simula reinicio del limitador en memoria.
        for _ in range(3):
            self.assertEqual((await self.request()).status_code, 204)
        self.assertEqual(self.mail.await_count, 5)
        async with self.sessions() as db:
            await db.execute(update(PasswordResetCode).values(created_at=datetime.now(timezone.utc) - timedelta(days=2)))
            await db.commit()
        _hits.clear()
        await self.request()
        self.assertEqual(self.mail.await_count, 6)

    async def test_revocation_failure_rolls_back_password_and_code(self):
        login = await self.post("login", email=self.email, password=self.old)
        self.assertEqual(login.status_code, 200)
        await self.request()
        token = self.token()
        async with self.sessions.begin() as db:
            await db.execute(text("""
                CREATE TRIGGER qa_revoke_failure BEFORE UPDATE ON refresh_sessions
                BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END
            """))
        with self.assertLogs("agecare.errors", level="ERROR"):
            self.assertEqual((await self.reset(token)).status_code, 500)
        async with self.sessions.begin() as db:
            user = await db.get(User, self.user.id)
            self.assertEqual(user.password_hash, self.user.password_hash)
            self.assertFalse(user.password_was_reset)
            self.assertIsNone((await db.scalars(select(PasswordResetCode))).one().used_at)
            self.assertIsNone((await db.scalars(select(RefreshSession))).one().revoked_at)
            await db.execute(text("DROP TRIGGER qa_revoke_failure"))
        self.assertEqual((await self.reset(token)).status_code, 204)

    async def test_disabled_and_failed_delivery_do_not_expose_secrets(self):
        self.settings.email_enabled = False
        with self.assertLogs(level="INFO") as logs:
            disabled = await self.request()
            self.mail.assert_not_awaited()
            self.settings.email_enabled = True
            self.mail.side_effect = httpx.ConnectError(self.email)
            failed = await self.request()
            token = self.token()
            await self.reset(token, "short")
        self.assertEqual((disabled.status_code, disabled.content), (204, b""))
        self.assertEqual((failed.status_code, failed.content), (204, b""))
        output = "\n".join(logs.output)
        self.assertIn("password_recovery_delivery_unavailable", output)
        for secret in (self.email, token, recovery.digest(self.email, token), "short", self.old):
            self.assertNotIn(secret, output)
