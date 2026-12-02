"""Pruebas HTTP de /usage/events: deduplicación, sesión y rechazo sin autenticación."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import httpx
from console_delivery_fixtures import DeliveryAwareTransport
from sqlalchemy import JSON, event, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.main import app
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token, hash_password
from app.models.patient import Patient
from app.models.product import RefreshSession
from app.models.user import User
from app.models.enums import RoleType


RAW_TABLES = """
CREATE TABLE feature_usage_events (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    event_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    feature TEXT NOT NULL,
    action TEXT NOT NULL,
    received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, event_id)
)
"""


class UsageEventsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = hash_password("Synthetic123!")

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
        from console_delivery_fixtures import delivery_columns
        async with self.engine.begin() as connection:
            await delivery_columns(connection)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        delivery_session_patch = patch("app.core.database.AsyncSessionLocal", self.sessions)
        delivery_session_patch.start()
        self.addCleanup(delivery_session_patch.stop)

        async def database():
            async with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = database
        self.client = httpx.AsyncClient(
            transport=DeliveryAwareTransport(app=app), base_url="http://testserver"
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

    def auth_header(self, session_id=None):
        token = create_access_token(self.user.id, session_id)
        return {"Authorization": "Bearer " + token}

    async def test_console_event_contract_and_local_commit(self):
        import json
        from unittest.mock import patch
        from pydantic import SecretStr
        from app.core.config import get_settings
        from app.integrations.console_client import console

        sent = []
        def respond(request):
            sent.extend(json.loads(request.content)["events"])
            return httpx.Response(202, json={"inserted": 3, "rejected": []})
        settings = get_settings().model_copy(update=dict(console_integration_enabled=True,
            console_base_url="https://console.invalid", admin_integration_token=SecretStr(uuid4().hex)))
        events = [dict(event_id=str(uuid4()), feature=key, action="opened", platform="ios", app_version="1.0")
                  for key in ("home", "caregiver_register", "premium_reports")]
        with patch("app.integrations.console_client.get_settings", return_value=settings), \
                patch.object(console, "transport", httpx.MockTransport(respond)):
            result = await self.client.post("/api/v1/usage/events", json={"events": events},
                                            headers=self.auth_header(self.session_id))
        self.assertEqual(result.status_code, 204)
        self.assertEqual(len(sent), 3)
        # La entrega reclama por event_id (orden fijo de bloqueo): el orden de envío no importa.
        by_id = {wire["event_id"]: wire for wire in sent}
        self.assertEqual(len(by_id), 3)
        for event, feature in zip(events, ("home_traffic_light", "checkin", "premium_reports")):
            wire = by_id[event["event_id"]]
            self.assertIsNotNone(datetime.fromisoformat(wire.pop("occurred_at")).utcoffset())
            self.assertEqual(wire, dict(event_id=event["event_id"], feature_key=feature, platform="ios",
                                        app_version="1.0", user_id=str(self.user.id), app_role="family",
                                        session_id=str(self.session_id)))

    async def test_opening_a_feature_is_recorded_once(self):
        response = await self.client.post(
            "/api/v1/usage/events",
            json={"event_id": str(uuid4()), "feature": "medications", "action": "opened"},
            headers=self.auth_header(self.session_id),
        )
        self.assertEqual(response.status_code, 204)
        async with self.sessions() as db:
            count = (await db.execute(text("SELECT COUNT(*) FROM feature_usage_events"))).scalar_one()
        self.assertEqual(count, 1)

    async def test_repeating_the_same_event_id_is_idempotent(self):
        event_id = str(uuid4())
        for _ in range(2):
            response = await self.client.post(
                "/api/v1/usage/events",
                json={"event_id": event_id, "feature": "home", "action": "opened"},
                headers=self.auth_header(self.session_id),
            )
            self.assertEqual(response.status_code, 204)
        async with self.sessions() as db:
            count = (await db.execute(text("SELECT COUNT(*) FROM feature_usage_events"))).scalar_one()
        self.assertEqual(count, 1)

    async def test_batches_validate_atomically_and_retry_without_duplicates(self):
        features = ("home_traffic_light", "medications", "checkin", "photos", "entertainment",
                    "ai_assistant", "marketplace", "sos", "music_director", "home", "caregiver_register")
        rows = [dict(event_id=str(uuid4()), feature=name, action="opened") for name in features]
        path = "/api/v1/usage/events"
        headers = self.auth_header(self.session_id)
        for batch in ([], [rows[0]] * 51, [rows[0], dict(rows[1], feature="invalid")]):
            self.assertEqual((await self.client.post(path, json={"events": batch}, headers=headers)).status_code, 422)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM feature_usage_events")), 0)
        insert_calls = []
        def count_insert(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO feature_usage_events"):
                insert_calls.append(executemany)

        event.listen(self.engine.sync_engine, "before_cursor_execute", count_insert)
        for _ in range(2):
            result = await self.client.post(path, json={"events": rows + [rows[0]]}, headers=headers)
            self.assertEqual(result.status_code, 204)
        self.assertEqual(insert_calls, [False, False])
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM feature_usage_events")), len(features))

    async def test_request_without_token_is_rejected(self):
        response = await self.client.post(
            "/api/v1/usage/events",
            json={"event_id": str(uuid4()), "feature": "home", "action": "opened"},
        )
        self.assertEqual(response.status_code, 401)

    async def test_token_without_session_id_is_rejected(self):
        response = await self.client.post(
            "/api/v1/usage/events",
            json={"event_id": str(uuid4()), "feature": "home", "action": "opened"},
            headers=self.auth_header(None),
        )
        self.assertEqual(response.status_code, 401)

    async def test_revoked_session_is_rejected_before_usage_check(self):
        from sqlalchemy import select

        async with self.sessions() as db:
            session = await db.scalar(
                select(RefreshSession).where(RefreshSession.family_id == self.session_id)
            )
            session.revoked_at = datetime.now(timezone.utc)
            await db.commit()
        response = await self.client.post(
            "/api/v1/usage/events",
            json={"event_id": str(uuid4()), "feature": "home", "action": "opened"},
            headers=self.auth_header(self.session_id),
        )
        self.assertEqual(response.status_code, 401)

    async def test_unknown_feature_is_a_validation_error(self):
        response = await self.client.post(
            "/api/v1/usage/events",
            json={"event_id": str(uuid4()), "feature": "billing", "action": "opened"},
            headers=self.auth_header(self.session_id),
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")

    async def test_events_are_rate_limited_per_ip(self):
        headers = self.auth_header(self.session_id)
        for _ in range(60):
            response = await self.client.post(
                "/api/v1/usage/events",
                json={"event_id": str(uuid4()), "feature": "home", "action": "opened"},
                headers=headers,
            )
            self.assertEqual(response.status_code, 204)
        blocked = await self.client.post(
            "/api/v1/usage/events",
            json={"event_id": str(uuid4()), "feature": "home", "action": "opened"},
            headers=headers,
        )
        self.assertEqual(blocked.status_code, 429)


if __name__ == "__main__":
    unittest.main()
