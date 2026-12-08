"""Pruebas HTTP de /terms: versión vigente y aceptación explícita."""
import sqlite3
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import JSON, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.main import app
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token, hash_password
from app.models.patient import Patient
from app.models.product import RefreshSession
from app.models.user import User
from app.models.enums import RoleType

# terms.py también pasa UUID de Python a SQL crudo sin bindparam tipado;
# ver la misma nota en test_support.py.
sqlite3.register_adapter(uuid.UUID, lambda value: str(value))

RAW_TABLES = """
CREATE TABLE terms_acceptances (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    version TEXT NOT NULL,
    accepted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, version)
)
"""

CURRENT_VERSION = "2026-11-01"
TERMS_URL = "https://agecare.example.com/terminos"


class TermsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = hash_password("Synthetic123!")

    def fake_settings(self, **overrides):
        values = dict(terms_version="", terms_url=None)
        values.update(overrides)
        return SimpleNamespace(**values)

    async def asyncSetUp(self):
        _hits.clear()
        self.original = {
            key: Patient.__table__.c[key].type for key in ["conditions", "extra"]
        }
        for key in self.original:
            Patient.__table__.c[key].type = JSON()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.execute(text(RAW_TABLES))
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async def database():
            async with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = database
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )
        self.session_id = uuid4()
        async with self.sessions() as db:
            self.user = User(
                id=uuid4(),
                full_name="Cuenta ficticia familiar",
                email="familiar@example.com",
                password_hash=self.password,
                profile_role=RoleType.FAMILY,
                email_verified=True,
            )
            db.add(self.user)
            db.add(RefreshSession(
                id=uuid4(),
                family_id=self.session_id,
                user_id=self.user.id,
                token_hash="fixture-hash",
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            ))
            await db.commit()

    async def asyncTearDown(self):
        app.dependency_overrides.clear()
        _hits.clear()
        await self.client.aclose()
        await self.engine.dispose()
        for key, value in self.original.items():
            Patient.__table__.c[key].type = value

    def headers(self):
        return {"Authorization": "Bearer " + create_access_token(self.user.id, self.session_id)}

    def configured(self, **overrides):
        values = dict(terms_version=CURRENT_VERSION, terms_url=TERMS_URL)
        values.update(overrides)
        return self.fake_settings(**values)

    async def test_without_configuration_requires_accepting_builtin_documents(self):
        with patch("app.features.terms.get_settings", return_value=self.fake_settings()):
            response = await self.client.get("/api/v1/terms/current", headers=self.headers())
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["configured"])
        self.assertTrue(body["requires_acceptance"])
        self.assertEqual({doc["document"] for doc in body["documents"]}, {"terms", "privacy"})
        self.assertTrue(all(doc["version"].startswith("agecare-app-") for doc in body["documents"]))
        with patch("app.features.terms.get_settings", return_value=self.fake_settings()):
            accepted = await self.client.post("/api/v1/terms/accept", headers=self.headers(),
                                              json={"version": body["version"]})
            self.assertEqual(accepted.status_code, 200, accepted.text)
            again = await self.client.get("/api/v1/terms/current", headers=self.headers())
            self.assertFalse(again.json()["requires_acceptance"])

    async def test_unauthenticated_request_is_rejected(self):
        with patch("app.features.terms.get_settings", return_value=self.configured()):
            response = await self.client.get("/api/v1/terms/current")
        self.assertEqual(response.status_code, 401)

    async def test_configured_terms_require_acceptance_until_accepted(self):
        with patch("app.features.terms.get_settings", return_value=self.configured()):
            before = await self.client.get("/api/v1/terms/current", headers=self.headers())
            self.assertTrue(before.json()["requires_acceptance"])
            self.assertEqual(before.json()["url"], TERMS_URL)

            accept = await self.client.post(
                "/api/v1/terms/accept", json={"version": CURRENT_VERSION}, headers=self.headers()
            )
            self.assertEqual(accept.status_code, 200)

            after = await self.client.get("/api/v1/terms/current", headers=self.headers())
        self.assertFalse(after.json()["requires_acceptance"])
        self.assertIsNotNone(after.json()["accepted_at"])

    async def test_accepting_an_outdated_version_is_rejected(self):
        with patch("app.features.terms.get_settings", return_value=self.configured()):
            response = await self.client.post(
                "/api/v1/terms/accept", json={"version": "2025-01-01"}, headers=self.headers()
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "TERMS_VERSION_CHANGED")

    async def test_accepting_twice_is_idempotent(self):
        with patch("app.features.terms.get_settings", return_value=self.configured()):
            for _ in range(2):
                response = await self.client.post(
                    "/api/v1/terms/accept", json={"version": CURRENT_VERSION}, headers=self.headers()
                )
                self.assertEqual(response.status_code, 200)
        async with self.sessions() as db:
            count = (await db.execute(text("SELECT COUNT(*) FROM terms_acceptances"))).scalar_one()
        self.assertEqual(count, 1)

    async def test_accepting_without_configured_terms_is_rejected(self):
        with patch("app.features.terms.get_settings", return_value=self.fake_settings()):
            response = await self.client.post(
                "/api/v1/terms/accept", json={"version": "cualquiera"}, headers=self.headers()
            )
        self.assertEqual(response.status_code, 409)

    async def test_a_new_version_requires_acceptance_again(self):
        with patch("app.features.terms.get_settings", return_value=self.configured()):
            await self.client.post(
                "/api/v1/terms/accept", json={"version": CURRENT_VERSION}, headers=self.headers()
            )
        new_version = "2026-12-01"
        with patch("app.features.terms.get_settings",
                   return_value=self.configured(terms_version=new_version)):
            current = await self.client.get("/api/v1/terms/current", headers=self.headers())
        self.assertTrue(current.json()["requires_acceptance"])
        self.assertEqual(current.json()["version"], new_version)


if __name__ == "__main__":
    unittest.main()
