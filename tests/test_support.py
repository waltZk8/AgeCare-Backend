"""Pruebas HTTP de /support: tickets privados, calificación y puente con la consola."""
import sqlite3
import secrets
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

# support.py pasa objetos UUID de Python directo a SQL crudo sin bindparam
# tipado (a diferencia de usage.py). asyncpg los adapta de forma implícita;
# el driver sqlite3 no, así que se registra el mismo adaptador aquí solo
# para poder ejercitar el endpoint sobre SQLite en esta prueba.
sqlite3.register_adapter(uuid.UUID, lambda value: str(value))

import httpx
from console_delivery_fixtures import DeliveryAwareTransport
from pydantic import SecretStr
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


RAW_TABLES = """
CREATE TABLE support_tickets (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject TEXT NOT NULL,
    message TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    reply TEXT,
    rating INTEGER CHECK (rating BETWEEN 1 AND 5),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    replied_at TIMESTAMP
)
"""

FIXTURE_KEY = "fixture-support-bridge-key-at-least-32-chars"


class SupportTicketsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = hash_password("Synthetic123!")

    def fake_settings(self, **overrides):
        values = dict(support_bridge_key=SecretStr(""))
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
        async with self.sessions() as db:
            self.users = {}
            for role in ["family", "caregiver"]:
                session_id = uuid4()
                user = User(
                    id=uuid4(),
                    full_name="Cuenta ficticia " + role,
                    email=role + "@example.com",
                    password_hash=self.password,
                    profile_role=RoleType(role),
                    email_verified=True,
                )
                db.add(user)
                db.add(RefreshSession(
                    id=uuid4(),
                    family_id=session_id,
                    user_id=user.id,
                    token_hash="fixture-hash-" + role,
                    expires_at=datetime.now(timezone.utc) + timedelta(days=1),
                ))
                self.users[role] = (user, session_id)
            await db.commit()

    async def asyncTearDown(self):
        app.dependency_overrides.clear()
        _hits.clear()
        await self.client.aclose()
        await self.engine.dispose()
        for key, value in self.original.items():
            Patient.__table__.c[key].type = value

    def headers(self, role):
        user, session_id = self.users[role]
        return {"Authorization": "Bearer " + create_access_token(user.id, session_id)}

    async def create_ticket(self, role="family", subject="No puedo abrir fotos", message="Aparece un error ficticio al abrir fotos."):
        return await self.client.post(
            "/api/v1/support/tickets",
            json={"subject": subject, "message": message},
            headers=self.headers(role),
        )

    # --- tickets propios ---

    async def prepare_receiver(self):
        async with self.sessions() as db:
            for column in ("ticket_number INTEGER", "csat_survey_id TEXT", "resolved_at TIMESTAMP"):
                await db.execute(text("ALTER TABLE support_tickets ADD COLUMN " + column))
            await db.execute(text("CREATE TABLE admin_notification_receipts (idempotency_key TEXT PRIMARY KEY)"))
            await db.commit()
        self.token = secrets.token_urlsafe()
        settings = self.fake_settings(admin_app_notify_token=SecretStr(self.token), admin_rate_limit_per_minute=100)
        self.enterContext(patch("app.features.admin_notifications.get_settings", return_value=settings))
        self.ticket_id = (await self.create_ticket()).json()["id"]
        return dict(type="ticket.resolved", ticket_id=self.ticket_id, ticket_number=1482,
                    subject="Caso ficticio", user_id=str(self.users["family"][0].id),
                    user_email="qa@example.com", csat_survey_id=str(uuid4()))

    async def notify(self, payload, key, token=None):
        return await self.client.post("/api/v1/admin/notifications", json=payload, headers={
            "Authorization": "Bearer " + (self.token if token is None else token), "Idempotency-Key": key})

    async def test_console_ticket_reply_and_csat_keep_local_receipts(self):
        import json
        from app.core.config import get_settings
        from app.integrations.console_client import console

        calls = []
        def respond(request):
            calls.append((request.url.path, json.loads(request.content)))
            if request.url.path.endswith("/csat"):
                raise httpx.ConnectTimeout("synthetic outage")
            return httpx.Response(201, json={"created": True})

        settings = get_settings().model_copy(update={
            "console_integration_enabled": True, "console_base_url": "https://console.invalid",
            "admin_integration_token": SecretStr(uuid4().hex),
        })
        async with self.sessions() as db:
            await db.execute(text("ALTER TABLE support_tickets ADD COLUMN priority TEXT DEFAULT 'medium'"))
            await db.execute(text("ALTER TABLE support_tickets ADD COLUMN plan TEXT"))
            await db.execute(text("CREATE TABLE support_user_replies (id TEXT PRIMARY KEY, ticket_id TEXT, body TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"))
            await db.commit()
        from console_delivery_fixtures import delivery_columns
        async with self.engine.begin() as connection:
            await delivery_columns(connection)
        with patch("app.integrations.console_client.get_settings", return_value=settings), \
                patch.object(console, "transport", httpx.MockTransport(respond)):
            created = await self.create_ticket()
            self.assertEqual(created.status_code, 201)
            ticket = created.json()["id"]
            user = self.users["family"][0]
            self.assertEqual(calls[0][1], dict(
                ticket_id=ticket, subject="No puedo abrir fotos", description="Aparece un error ficticio al abrir fotos.",
                user_id=str(user.id), user_name=user.full_name, user_email=user.email, user_role="family",
                priority="medium", category="other", context={},
            ))
            ticket_payload = {"subject": "Ficticio", "message": "Prueba", "plan": "gold", "priority": "high"}
            explicit = await self.client.post("/api/v1/support/tickets", json=ticket_payload,
                                              headers=self.headers("family"))
            self.assertEqual(explicit.status_code, 201)
            self.assertEqual((calls[-1][1]["plan"], calls[-1][1]["priority"]), ("gold", "high"))
            async with self.sessions() as db:
                metadata = (await db.execute(text("SELECT plan, priority FROM support_tickets WHERE id=:id"),
                                             {"id": explicit.json()["id"]})).one()
                self.assertEqual(tuple(metadata), ("gold", "high"))
            path = f"/api/v1/support/tickets/{ticket}"
            reply = dict(reply_id=str(uuid4()), body="Texto ficticio")
            denied = await self.client.post(path + "/replies", json=reply, headers=self.headers("caregiver"))
            self.assertEqual(denied.status_code, 404)
            for _ in range(2):
                result = await self.client.post(path + "/replies", json=reply, headers=self.headers("family"))
                self.assertEqual(result.status_code, 201)
                self.assertEqual(calls[-1][1], reply | dict(user_id=str(user.id), user_name=user.full_name))
            async with self.sessions() as db:
                self.assertEqual(await db.scalar(text("SELECT COUNT(*) FROM support_user_replies")), 1)
                await db.execute(text("UPDATE support_tickets SET reply='Ficticio'"))
                await db.commit()
            rated = await self.client.put(path + "/rating", json={"rating": 4, "comment": "Prueba"},
                                          headers=self.headers("family"))
            self.assertEqual(rated.status_code, 200)
            self.assertEqual(calls[-2:], [(f"/api/v1/admin/integration/tickets/{ticket}/csat",
                                           {"score": 4, "comment": "Prueba"})] * 2)

    async def test_receiver_off_before_migration(self):
        with patch("app.features.admin_notifications.get_settings",
                   return_value=self.fake_settings(admin_app_notify_token=SecretStr(""))):
            response = await self.client.post("/api/v1/admin/notifications", content=b"{")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (503, "INTEGRATION_DISABLED"))
        created = await self.create_ticket()
        listed = await self.client.get("/api/v1/support/tickets", headers=self.headers("family"))
        self.assertEqual(listed.json()["items"][0]["id"], created.json()["id"])

    async def test_receiver_requires_service_token_and_valid_notice(self):
        payload = await self.prepare_receiver()
        for response in [await self.notify(payload, "qa", token="wrong"),
                         await self.client.post("/api/v1/admin/notifications", json=payload)]:
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (401, "INVALID_SERVICE_TOKEN"))
        for changes in [dict(ticket_number="1482"), dict(subject="  "), dict(extra=1), dict(user_email="invalid")]:
            response = await self.notify(payload | changes, "qa")
            self.assertEqual(response.status_code, 422)
            self.assertEqual(set(response.json()["error"]), {"code", "message", "details", "request_id"})
        self.assertEqual((await self.notify(payload, "")).status_code, 422)
        wrong_owner = payload | dict(user_id=str(self.users["caregiver"][0].id))
        ignored = await self.notify(wrong_owner, "retry")
        self.assertEqual((ignored.status_code, ignored.json()), (200, {"created": False, "ignored": True}))
        self.assertEqual((await self.notify(payload, "retry")).status_code, 201)

    async def test_receiver_resolves_without_reply(self):
        payload = await self.prepare_receiver()
        self.assertEqual((await self.notify(payload, "resolved")).status_code, 201)
        async with self.sessions() as db:
            row = (await db.execute(text("SELECT * FROM support_tickets"))).mappings().one()
            self.assertEqual(row["csat_survey_id"], payload["csat_survey_id"])
            self.assertIsNotNone(row["resolved_at"])
        response = await self.client.put(f"/api/v1/support/tickets/{self.ticket_id}/rating",
                                         headers=self.headers("family"), json={"rating": 5})
        self.assertEqual(response.status_code, 200)

    async def test_receiver_replies_once_then_enables_csat(self):
        resolved = await self.prepare_receiver()
        reply = resolved.copy()
        del reply["csat_survey_id"]
        reply.update(type="ticket.reply", reply_id=str(uuid4()), body="Respuesta ficticia",
                     author_name="Equipo QA", created_at="2026-11-22T12:00:00Z")
        for stamp in ["2026-11-22T12:00:00", "1700000000", 1700000000]:
            invalid = await self.notify(reply | dict(created_at=stamp), "first")
            self.assertEqual(invalid.status_code, 422)
        for expected in [201, 200]:
            start = time.monotonic()
            response = await self.notify(reply, "first")
            self.assertLess(time.monotonic() - start, 5)
            self.assertEqual((response.status_code, response.json()), (expected, {"created": expected == 201}))
        listing = await self.client.get("/api/v1/support/tickets", headers=self.headers("family"))
        ticket = listing.json()["items"][0]
        self.assertEqual(ticket["reply"], reply["body"])
        self.assertFalse(ticket["can_rate"])
        self.assertEqual(ticket["ticket_number"], 1482)
        response = await self.client.put(f"/api/v1/support/tickets/{self.ticket_id}/rating",
                                         headers=self.headers("family"), json={"rating": 4})
        self.assertEqual(response.status_code, 404)
        self.assertEqual((await self.notify(resolved, "close")).status_code, 201)
        listing = await self.client.get("/api/v1/support/tickets", headers=self.headers("family"))
        self.assertTrue(listing.json()["items"][0]["can_rate"])
        async with self.sessions() as db:
            self.assertEqual((await db.execute(text("SELECT count(*) FROM admin_notification_receipts"))).scalar(), 2)

    async def test_creating_a_ticket_lists_it_for_its_owner(self):
        created = await self.create_ticket()
        self.assertEqual(created.status_code, 201)
        listed = await self.client.get("/api/v1/support/tickets", headers=self.headers("family"))
        self.assertEqual(listed.status_code, 200)
        items = listed.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], created.json()["id"])
        self.assertIsNone(items[0]["reply"])
        self.assertEqual(items[0]["category"], "other")

    async def test_empty_subject_is_a_validation_error(self):
        response = await self.create_ticket(subject="   ")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")

    async def test_ticket_without_authentication_is_rejected(self):
        response = await self.client.post(
            "/api/v1/support/tickets", json={"subject": "Hola", "message": "Mensaje ficticio"}
        )
        self.assertEqual(response.status_code, 401)

    async def test_a_user_cannot_see_another_users_tickets(self):
        await self.create_ticket(role="family")
        listed = await self.client.get("/api/v1/support/tickets", headers=self.headers("caregiver"))
        self.assertEqual(listed.json()["items"], [])

    async def test_ticket_creation_is_rate_limited(self):
        for _ in range(8):
            response = await self.create_ticket()
            self.assertEqual(response.status_code, 201)
        blocked = await self.create_ticket()
        self.assertEqual(blocked.status_code, 429)

    # --- calificación ---

    async def test_cannot_rate_a_ticket_without_a_reply(self):
        created = await self.create_ticket()
        rating = await self.client.put(
            f"/api/v1/support/tickets/{created.json()['id']}/rating",
            json={"rating": 5},
            headers=self.headers("family"),
        )
        self.assertEqual(rating.status_code, 404)

    async def test_rating_out_of_range_is_a_validation_error(self):
        created = await self.create_ticket()
        rating = await self.client.put(
            f"/api/v1/support/tickets/{created.json()['id']}/rating",
            json={"rating": 6},
            headers=self.headers("family"),
        )
        self.assertEqual(rating.status_code, 422)

    async def test_a_user_cannot_rate_another_users_ticket(self):
        created = await self.create_ticket(role="family")
        async with self.sessions() as db:
            await db.execute(
                text("UPDATE support_tickets SET reply='Respuesta ficticia' WHERE id=:id"),
                {"id": created.json()["id"]},
            )
            await db.commit()
        rating = await self.client.put(
            f"/api/v1/support/tickets/{created.json()['id']}/rating",
            json={"rating": 5},
            headers=self.headers("caregiver"),
        )
        self.assertEqual(rating.status_code, 404)

    async def test_rating_succeeds_once_there_is_a_reply(self):
        created = await self.create_ticket(role="family")
        async with self.sessions() as db:
            await db.execute(
                text("UPDATE support_tickets SET reply='Respuesta ficticia' WHERE id=:id"),
                {"id": created.json()["id"]},
            )
            await db.commit()
        rating = await self.client.put(
            f"/api/v1/support/tickets/{created.json()['id']}/rating",
            json={"rating": 4},
            headers=self.headers("family"),
        )
        self.assertEqual(rating.status_code, 200)
        self.assertEqual(rating.json()["rating"], 4)
        for value, expected in [(4, 200), (1, 404)]:
            again = await self.client.put(rating.request.url, json={"rating": value}, headers=self.headers("family"))
            self.assertEqual(again.status_code, expected)

    async def test_category_on_both_lists_and_validation(self):
        path = "/api/v1/support/tickets"
        payload = dict(subject="Prueba", message="Mensaje ficticio", category="wearable_sync")
        self.assertEqual((await self.client.post(path, json=payload, headers=self.headers("family"))).status_code, 201)
        own = await self.client.get(path, headers=self.headers("family"))
        settings = self.fake_settings(support_bridge_key=SecretStr(FIXTURE_KEY))
        with patch("app.features.support.get_settings", return_value=settings):
            bridge = await self.client.get("/api/v1/support/bridge/tickets", headers={"X-Agecare-Support-Key": FIXTURE_KEY})
        for result in (own, bridge):
            self.assertEqual(result.json()["items"][0]["category"], "wearable_sync")
        payload["category"] = "invalid"
        self.assertEqual((await self.client.post(path, json=payload, headers=self.headers("family"))).status_code, 422)

    # --- puente con la consola ---

    async def test_bridge_is_disabled_by_default(self):
        created = await self.create_ticket()
        with patch("app.features.support.get_settings", return_value=self.fake_settings()):
            response = await self.client.get(
                "/api/v1/support/bridge/tickets", headers={"X-Agecare-Support-Key": "cualquier-valor"}
            )
        self.assertEqual(response.status_code, 401)

    async def test_bridge_rejects_a_wrong_key(self):
        await self.create_ticket()
        with patch("app.features.support.get_settings",
                   return_value=self.fake_settings(support_bridge_key=SecretStr(FIXTURE_KEY))):
            response = await self.client.get(
                "/api/v1/support/bridge/tickets", headers={"X-Agecare-Support-Key": "clave-incorrecta-pero-larga-00000"}
            )
        self.assertEqual(response.status_code, 401)

    async def test_bridge_lists_unanswered_tickets_and_can_reply(self):
        created = await self.create_ticket()
        ticket_id = created.json()["id"]
        settings = self.fake_settings(support_bridge_key=SecretStr(FIXTURE_KEY))
        headers = {"X-Agecare-Support-Key": FIXTURE_KEY}
        with patch("app.features.support.get_settings", return_value=settings):
            pending = await self.client.get("/api/v1/support/bridge/tickets", headers=headers)
            self.assertEqual(pending.status_code, 200)
            self.assertEqual([item["id"] for item in pending.json()["items"]], [ticket_id])

            replied = await self.client.put(
                f"/api/v1/support/bridge/tickets/{ticket_id}/reply",
                json={"reply": "Ya revisamos tu caso ficticio."},
                headers=headers,
            )
            self.assertEqual(replied.status_code, 200)

            pending_again = await self.client.get("/api/v1/support/bridge/tickets", headers=headers)
            self.assertEqual(pending_again.json()["items"], [])

        own_tickets = await self.client.get("/api/v1/support/tickets", headers=self.headers("family"))
        self.assertEqual(own_tickets.json()["items"][0]["reply"], "Ya revisamos tu caso ficticio.")

    async def test_bridge_cannot_overwrite_an_existing_reply(self):
        created = await self.create_ticket()
        ticket_id = created.json()["id"]
        settings = self.fake_settings(support_bridge_key=SecretStr(FIXTURE_KEY))
        headers = {"X-Agecare-Support-Key": FIXTURE_KEY}
        with patch("app.features.support.get_settings", return_value=settings):
            await self.client.put(
                f"/api/v1/support/bridge/tickets/{ticket_id}/reply",
                json={"reply": "Primera respuesta ficticia."},
                headers=headers,
            )
            second = await self.client.put(
                f"/api/v1/support/bridge/tickets/{ticket_id}/reply",
                json={"reply": "Segunda respuesta distinta."},
                headers=headers,
            )
        self.assertEqual(second.status_code, 404)


if __name__ == "__main__":
    unittest.main()
