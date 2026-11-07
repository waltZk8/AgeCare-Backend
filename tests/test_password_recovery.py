"""Isolated HTTP recovery regression; no real email or production data."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from types import SimpleNamespace
from uuid import uuid4
import httpx
from pydantic import SecretStr
from sqlalchemy import JSON, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.main import app
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import hash_password, create_access_token
from app.models.user import User
from app.models.patient import Patient
from app.models.enums import RoleType
from app.models.password_reset import PasswordReset
from app.features.email_confirmation import token_digest


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _hits.clear()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        self.types = {k: Patient.__table__.c[k].type for k in ('conditions', 'extra')}
        for k in self.types:
            Patient.__table__.c[k].type = JSON()
        async with self.engine.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async def database():
            async with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = database
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver')
        self.sent = []
        async def delivery(email, token):
            self.sent.append((email, token))
        self.mail = patch('app.features.auth.password_recovery.deliver_recovery', side_effect=delivery)
        self.config = patch('app.features.auth.password_recovery.get_settings', return_value=SimpleNamespace(
            email_enabled=True, brevo_api_key=SecretStr('fictional'), email_from='test@example.com', app_public_url='https://agecare.example.com', cors_origins=[]))
        self.mail.start()
        self.config.start()
        self.user_id = uuid4()
        async with self.sessions() as db:
            db.add(User(id=self.user_id, full_name='Ficticia', email='recovery@example.com', profile_role=RoleType.FAMILY, email_verified=True, password_hash=hash_password('OldPass123!')))
            await db.commit()

    async def asyncTearDown(self):
        self.mail.stop()
        self.config.stop()
        app.dependency_overrides.clear()
        _hits.clear()
        await self.client.aclose()
        await self.engine.dispose()
        for k, t in self.types.items():
            Patient.__table__.c[k].type = t

    async def recover(self, email='recovery@example.com'):
        return await self.client.post('/api/v1/auth/password/recovery', json={'email': email})

    async def reset(self, token, password='NewPass456!'):
        return await self.client.post('/api/v1/auth/password/reset', json={'reset_token': token, 'new_password': password})

    async def test_generic_acceptance_hash_only_and_cooldown(self):
        exists = await self.recover('RECOVERY@example.com')
        unknown = await self.recover('unknown@example.com')
        self.assertEqual((exists.status_code, exists.content), (202, b''))
        self.assertEqual((unknown.status_code, unknown.content), (202, b''))
        self.assertEqual(exists.headers['cache-control'], 'no-store')
        await self.recover()
        self.assertEqual(len(self.sent), 1)
        async with self.sessions() as db:
            row = await db.scalar(select(PasswordReset))
            self.assertEqual(row.token_hash, token_digest(self.sent[0][1]))
            self.assertNotEqual(row.token_hash, self.sent[0][1])

    async def test_reset_revokes_all_sessions_and_prevents_token_reuse(self):
        tokens = []
        for _ in range(2):
            response = await self.client.post('/api/v1/auth/login', json={'email': 'recovery@example.com', 'password': 'OldPass123!'})
            self.assertEqual(response.status_code, 200, response.text)
            tokens.append(response.json())
            self.client.cookies.clear()
        legacy = create_access_token(self.user_id)
        await self.recover()
        token = self.sent[0][1]
        response = await self.reset(token)
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual((await self.reset(token)).status_code, 400)
        for entry in tokens:
            self.assertEqual((await self.client.get('/api/v1/users/me', headers={'Authorization': 'Bearer '+entry['access_token']})).status_code, 401)
            self.assertEqual((await self.client.post('/api/v1/auth/refresh', json={'refresh_token': entry['refresh_token']})).status_code, 401)
        self.assertEqual((await self.client.get('/api/v1/users/me', headers={'Authorization': 'Bearer '+legacy})).status_code, 401)
        old = await self.client.post('/api/v1/auth/login', json={'email': 'recovery@example.com', 'password': 'OldPass123!'})
        self.assertEqual(old.status_code, 401)
        new = await self.client.post('/api/v1/auth/login', json={'email': 'recovery@example.com', 'password': 'NewPass456!'})
        self.assertEqual(new.status_code, 200, new.text)
        me = await self.client.get('/api/v1/users/me', headers={'Authorization': 'Bearer '+new.json()['access_token']})
        self.assertEqual(me.status_code, 200)

    async def test_modified_expired_token_and_weak_password(self):
        await self.recover()
        token = self.sent[0][1]
        self.assertEqual((await self.reset('x'+token[1:])).status_code, 400)
        self.assertEqual((await self.reset(token, 'lettersOnly')).status_code, 422)
        async with self.sessions() as db:
            row = await db.scalar(select(PasswordReset))
            row.expires_at = datetime.now(timezone.utc)-timedelta(seconds=1)
            await db.commit()
        self.assertEqual((await self.reset(token)).status_code, 400)

    async def test_bad_origin_and_ip_abuse(self):
        bad = await self.client.post('/api/v1/auth/password/recovery', headers={'Origin': 'https://evil.example'}, json={'email': 'recovery@example.com'})
        self.assertEqual(bad.status_code, 403)
        self.assertFalse(self.sent)
        _hits.clear()
        for _ in range(5):
            self.assertEqual((await self.recover('unknown@example.com')).status_code, 202)
        self.assertEqual((await self.recover('unknown@example.com')).status_code, 429)

    async def test_disabled_email_does_not_create_a_token_or_claim_delivery(self):
        with patch('app.features.auth.password_recovery.get_settings', return_value=SimpleNamespace(email_enabled=False, brevo_api_key=SecretStr(''), email_from=None, app_public_url='https://agecare.example.com', cors_origins=[])):
            self.assertEqual((await self.recover()).status_code, 202)
        self.assertFalse(self.sent)
        async with self.sessions() as db:
            self.assertIsNone(await db.scalar(select(PasswordReset)))
