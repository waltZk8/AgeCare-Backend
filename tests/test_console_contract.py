"""Contrato de integración v1.1 y esquemas publicados por la consola.

Los límites (largos, formatos y nombres de campo) salen del OpenAPI de la
consola de pruebas, consultado el 01-12-2026.
"""
import base64
import json
import sqlite3
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from PIL import Image
from pydantic import SecretStr
from sqlalchemy import JSON, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token
from app.integrations.console_client import ConsoleClient, console
from app.integrations.console_sync import sync_once
from app.main import app
from app.models.circle import CircleAttachment, CircleMessage
from app.models.enums import RoleType
from app.models.marketplace import CaregiverListing
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.product import ProfessionalAsset, RefreshSession
from app.models.shared_care import CirclePhoto, PhotoStorageLock
from app.models.user import User

sqlite3.register_adapter(uuid.UUID, lambda value: str(value))

RAW_TABLES = (
    """CREATE TABLE support_tickets (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, subject TEXT NOT NULL, message TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'other', priority TEXT NOT NULL DEFAULT 'medium', plan TEXT,
        reply TEXT, rating INTEGER, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, replied_at TIMESTAMP,
        ticket_number INTEGER, csat_survey_id TEXT, resolved_at TIMESTAMP)""",
    """CREATE TABLE support_user_replies (
        id TEXT PRIMARY KEY, ticket_id TEXT NOT NULL, body TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    "CREATE TABLE admin_notification_receipts (idempotency_key TEXT PRIMARY KEY)",
    """CREATE TABLE terms_acceptances (
        user_id TEXT NOT NULL, version TEXT NOT NULL, accepted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, version))""",
    """CREATE TABLE feature_usage_events (
        user_id TEXT NOT NULL, event_id TEXT NOT NULL, session_id TEXT NOT NULL, feature TEXT NOT NULL,
        action TEXT NOT NULL, received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (user_id, event_id))""",
)
NOTIFY_TOKEN = "fixture-notify-token-for-tests-only"
STAMP = "2026-11-30T12:00:00+00:00"
LATER = "2026-11-30T13:00:00+00:00"


def png():
    output = BytesIO()
    Image.new("RGB", (4, 4), "white").save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode()


class ConsoleContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _hits.clear()
        for key in ("conditions", "extra"):
            column = Patient.__table__.c[key]
            self.addCleanup(setattr, column, "type", column.type)
            column.type = JSON()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            for statement in RAW_TABLES:
                await connection.execute(text(statement))
        from console_delivery_fixtures import delivery_columns
        async with self.engine.begin() as connection:
            await delivery_columns(connection)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async def database():
            async with self.sessions() as db:
                yield db

        self.enterContext(patch.dict(app.dependency_overrides, {get_db: database}))
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://app"))
        self.settings = get_settings().model_copy(update=dict(
            console_integration_enabled=False, console_base_url="https://console.invalid",
            admin_integration_token=SecretStr("fixture"), support_bridge_key=SecretStr("")))
        self.enterContext(patch("app.integrations.console_client.get_settings", return_value=self.settings))
        self.enterContext(patch("app.features.admin_notifications.get_settings", return_value=SimpleNamespace(
            admin_app_notify_token=SecretStr(NOTIFY_TOKEN), admin_rate_limit_per_minute=1000)))
        # Las tareas en segundo plano abren su propia sesión.
        self.enterContext(patch("app.core.database.AsyncSessionLocal", self.sessions))
        self.sent = []
        self.answers = {}
        self.enterContext(patch.object(console, "transport", httpx.MockTransport(self.receive)))
        self.pushed = AsyncMock()
        self.enterContext(patch("app.features.admin_notifications.notify_user", self.pushed, create=True))
        await self.seed()

    async def seed(self):
        self.users, self.session_ids = {}, {}
        people = [("family", "family", "familia@example.com", "standard"),
                  ("caregiver", "caregiver", "cuidadora@example.com", "standard"),
                  ("elder", "elder", "x1@assisted.agecare.invalid", "assisted"),
                  ("doctor", "doctor", "medico@example.com", "standard")]
        self.patient_id, self.message_id, self.photo_id = uuid4(), uuid4(), uuid4()
        async with self.sessions() as db:
            for key, role, email, kind in people:
                user = User(id=uuid4(), full_name="Cuenta " + key, email=email, password_hash="fixture",
                            profile_role=RoleType(role), email_verified=True, account_kind=kind)
                self.users[key], self.session_ids[key] = user, uuid4()
                db.add(user)
                db.add(RefreshSession(id=uuid4(), family_id=self.session_ids[key], user_id=user.id,
                                      token_hash="hash-" + key,
                                      expires_at=datetime.now(timezone.utc) + timedelta(days=1)))
            db.add(Patient(id=self.patient_id, full_name="Persona ficticia", birth_date=date(1950, 1, 1)))
            for key, role in (("family", RoleType.FAMILY), ("caregiver", RoleType.CAREGIVER),
                              ("elder", RoleType.ELDER)):
                db.add(PatientMember(patient_id=self.patient_id, user_id=self.users[key].id, role=role,
                                     is_owner=key == "family"))
            db.add(CircleMessage(id=self.message_id, patient_id=self.patient_id, author_id=self.users["elder"].id,
                                 author_role=RoleType.ELDER, text="Hoy me siento mal. Texto ofensivo"))
            db.add(CircleAttachment(message_id=self.message_id, patient_id=self.patient_id, kind="audio",
                                    media_type="audio/mpeg", size_bytes=3, duration_ms=1000, content=b"abc"))
            db.add(CirclePhoto(id=self.photo_id, patient_id=self.patient_id, author_id=self.users["family"].id,
                               caption="Foto ficticia", image=b"fixture"))
            db.add(PhotoStorageLock(id=1))
            db.add(CaregiverListing(user_id=self.users["caregiver"].id, display_name="Cuidadora ficticia",
                                    commune="Providencia", introduction="Presentación de prueba.",
                                    services="Compañía, Paseos; Medicamentos", availability="Mañanas",
                                    years_experience=3, published=True))
            await db.commit()

    def receive(self, request):
        path = request.url.path.split("integration/")[1]
        body = json.loads(request.content) if request.content else None
        self.sent.append((request.method, path, body))
        status, answer = self.answers.get(path, (200, {"created": True}))
        return httpx.Response(status, json=answer)

    def on(self):
        self.settings.console_integration_enabled = True

    def headers(self, role):
        token = create_access_token(self.users[role].id, self.session_ids[role])
        return {"Authorization": "Bearer " + token}

    async def call(self, method, path, role="family", **kwargs):
        response = await self.http.request(method, "/api/v1" + path, headers=self.headers(role), **kwargs)
        from app.integrations.console_delivery import wait_for_deliveries
        await wait_for_deliveries()
        return response

    async def notify(self, payload, key=None):
        return await self.http.post("/api/v1/admin/notifications", json=payload, headers={
            "Authorization": "Bearer " + NOTIFY_TOKEN, "Idempotency-Key": key or str(uuid4())})

    def decision(self, item_type, entity, action="remove", **extra):
        return dict(type="moderation.decision", moderation_item_id=str(uuid4()), item_type=item_type,
                    source_entity_id=str(entity), author_user_id=str(self.users["elder"].id),
                    decision="rejected" if action == "remove" else "approved", action=action,
                    reason_code="offensive" if action == "remove" else "",
                    decided_at="2026-11-23T15:10:00+00:00") | extra

    async def ticket(self, role="family", subject="El reloj no sincroniza"):
        response = await self.call("POST", "/support/tickets", role,
                                   json={"subject": subject, "message": "Texto ficticio"})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def resolved(self, ticket, role="family"):
        return dict(type="ticket.resolved", ticket_id=ticket, ticket_number=1482, subject="Caso",
                    user_id=str(self.users[role].id), user_email="qa@example.com", csat_survey_id=str(uuid4()))

    # --- lo que la app envía ---

    async def test_ticket_fits_console_limits_and_keeps_its_number(self):
        self.on()
        self.answers["tickets"] = (201, {"ticket_id": str(uuid4()), "number": 1482, "status": "open",
                                         "created": True})
        ticket = await self.ticket("elder", subject="Ayu")
        body = self.sent[-1][2]
        self.assertGreaterEqual(len(body["subject"]), 5)
        self.assertIn("Ayu", body["subject"])
        elder = self.users["elder"]
        self.assertEqual(body["user_email"], f"sin-correo.{elder.id}@agecare.example.com")
        listed = (await self.call("GET", "/support/tickets", "elder")).json()["items"][0]
        self.assertEqual(listed["id"], ticket)
        self.assertEqual(listed["ticket_number"], 1482)
        self.assertFalse(listed["can_rate"])
        await self.ticket("family")
        self.assertEqual(self.sent[-1][2]["user_email"], "familia@example.com")
        self.assertEqual(self.sent[-1][2]["subject"], "El reloj no sincroniza")

    async def test_ticket_is_kept_when_console_gives_no_number(self):
        self.on()
        self.answers["tickets"] = (422, {"error": {"code": "VALIDATION_ERROR"}})
        await self.ticket()
        listed = (await self.call("GET", "/support/tickets")).json()["items"][0]
        self.assertNotIn("ticket_number", listed)

    async def test_user_reply_reopens_a_resolved_ticket_and_is_listed(self):
        self.on()
        ticket = await self.ticket()
        self.assertEqual((await self.notify(self.resolved(ticket))).status_code, 201)
        reply = {"reply_id": str(uuid4()), "body": "Sigue igual"}
        response = await self.call("POST", f"/support/tickets/{ticket}/replies", json=reply)
        self.assertEqual(response.status_code, 201)
        listed = (await self.call("GET", "/support/tickets")).json()["items"][0]
        self.assertIsNone(listed["resolved_at"])
        self.assertFalse(listed["can_rate"])
        self.assertEqual([item["body"] for item in listed["replies"]], ["Sigue igual"])
        # Reintentar la misma respuesta no vuelve a abrir una resolución posterior.
        await self.notify(self.resolved(ticket))
        await self.call("POST", f"/support/tickets/{ticket}/replies", json=reply)
        listed = (await self.call("GET", "/support/tickets")).json()["items"][0]
        self.assertTrue(listed["can_rate"])

    async def test_report_fits_console_limits_and_keeps_full_reason(self):
        self.on()
        response = await self.call("POST", "/moderation/reports", json={
            "content_type": "message", "content_ref": str(self.message_id), "reason": "r" * 500})
        self.assertEqual(response.status_code, 201, response.text)
        body = self.sent[-1][2]
        self.assertEqual(len(body["report_reason"]), 300)
        async with self.sessions() as db:
            self.assertEqual(len(await db.scalar(text("SELECT reason FROM content_reports"))), 500)

    async def test_usage_version_fits_console_limit(self):
        self.on()
        self.answers["events"] = (202, {"inserted": 1})
        response = await self.call("POST", "/usage/events", json={
            "event_id": str(uuid4()), "feature": "photos", "action": "opened",
            "platform": "android", "app_version": "v" * 64})
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(len(self.sent[-1][2]["events"][0]["app_version"]), 20)

    # --- lo que la consola envía ---

    async def test_notices_never_block_the_console_queue(self):
        self.on()
        # Paso 15 de la lista: avisos de elementos que la app no tiene.
        unknown = self.resolved(str(uuid4()))
        response = await self.notify(unknown)
        self.assertEqual((response.status_code, response.json()), (200, {"created": False, "ignored": True}))
        for item_type in ("review", "chat_message", "photo", "caregiver_profile"):
            response = await self.notify(self.decision(item_type, uuid4()))
            self.assertEqual(response.status_code, 201, (item_type, response.text))
        self.pushed.assert_not_awaited()

    async def test_decision_is_idempotent_and_validated(self):
        payload = self.decision("chat_message", self.message_id)
        first = await self.notify(payload, "same")
        again = await self.notify(payload, "same")
        self.assertEqual([(first.status_code, first.json()), (again.status_code, again.json())],
                         [(201, {"created": True}), (200, {"created": False})])
        for change in ({"action": "burn"}, {"item_type": "user"}, {"source_entity_id": "1"},
                       {"decided_at": "2026-11-23T15:10:00"}):
            self.assertEqual((await self.notify(payload | change)).status_code, 422, change)

    async def test_rejected_message_leaves_the_app_and_keep_restores_it(self):
        async def visible():
            chat = await self.call("GET", f"/patients/{self.patient_id}/messages")
            self.assertEqual(chat.status_code, 200, chat.text)
            audio = await self.call("GET", f"/patients/{self.patient_id}/messages/attachments/{self.message_id}")
            inbox = await self.call("GET", "/notifications")
            keys = [item["key"] for item in inbox.json()["items"]]
            return ([item["message_id"] for item in chat.json()["items"]], audio.status_code,
                    f"chat:{self.message_id}" in keys)

        self.assertEqual(await visible(), ([str(self.message_id)], 200, True))
        self.assertEqual((await self.notify(self.decision("chat_message", self.message_id))).status_code, 201)
        self.assertEqual(await visible(), ([], 404, False))
        report = await self.call("POST", "/moderation/reports", json={
            "content_type": "message", "content_ref": str(self.message_id), "reason": "Otra vez"})
        self.assertEqual(report.status_code, 404)
        keep = self.decision("chat_message", self.message_id, "keep", decided_at="2026-11-24T10:00:00+00:00")
        self.assertEqual((await self.notify(keep)).status_code, 201)
        self.assertEqual(await visible(), ([str(self.message_id)], 200, True))

    async def test_rejected_message_is_not_used_by_the_assistant(self):
        from app.core.capabilities import capabilities
        from app.features.assistant_context import circle_context

        async def mood():
            async with self.sessions() as db:
                member = await db.scalar(select(PatientMember).where(
                    PatientMember.user_id == self.users["family"].id))
                patient = await db.get(Patient, self.patient_id)
                data, _ = await circle_context(
                    db, patient, member, datetime.now(timezone.utc), set(capabilities(member)))
                return "animo_compartido" in data

        self.assertTrue(await mood())
        await self.notify(self.decision("chat_message", self.message_id))
        self.assertFalse(await mood())

    async def test_rejected_photo_leaves_the_app_and_frees_its_place(self):
        base = f"/patients/{self.patient_id}/photos"
        async with self.sessions() as db:
            for number in range(19):
                db.add(CirclePhoto(patient_id=self.patient_id, author_id=self.users["family"].id,
                                   caption=f"Foto {number}", image=b"fixture"))
            await db.commit()
        upload = {"caption": "Nueva", "image_base64": png()}
        self.assertEqual((await self.call("POST", base, json=upload)).status_code, 409)
        await self.notify(self.decision("photo", self.photo_id))
        listed = (await self.call("GET", base)).json()["items"]
        self.assertNotIn(str(self.photo_id), [item["photo_id"] for item in listed])
        self.assertEqual((await self.call("GET", f"{base}/{self.photo_id}")).status_code, 404)
        created = await self.call("POST", base, json=upload)
        self.assertEqual(created.status_code, 201, created.text)

    async def test_support_notices_reach_inbox_and_phone_once(self):
        self.on()
        ticket = await self.ticket()
        reply = self.resolved(ticket) | dict(type="ticket.reply", reply_id=str(uuid4()), body="Revisando",
                                             author_name="Soporte", created_at=datetime.now(timezone.utc).isoformat())
        del reply["csat_survey_id"]
        for _ in range(2):
            await self.notify(reply, "reply-1")
        await self.notify(self.resolved(ticket), "resolved-1")
        self.assertEqual(self.pushed.await_count, 2)
        self.assertEqual(self.pushed.await_args.args[0], self.users["family"].id)
        inbox = (await self.call("GET", "/notifications")).json()["items"]
        titles = {item["key"].split(":")[0]: item["title"] for item in inbox if item["view"] == "support"}
        self.assertEqual(set(titles), {"support", "survey"})
        for key in [item["key"] for item in inbox if item["view"] == "support"]:
            self.assertEqual((await self.call("POST", "/notifications/read", json={"key": key})).status_code, 200)
        # Una respuesta posterior vuelve a aparecer sin leer.
        later = reply | dict(reply_id=str(uuid4()),
                             created_at=(datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat())
        await self.notify(later, "reply-2")
        inbox = (await self.call("GET", "/notifications")).json()["items"]
        unread = [item["key"] for item in inbox if item["view"] == "support" and not item["read"]]
        self.assertEqual([key.split(":")[0] for key in unread], ["support"])

    # --- cuidadoras ---

    async def test_catalog_requires_console_approval_only_when_integrated(self):
        caregiver = self.users["caregiver"].id
        async with self.sessions() as db:
            db.add(ProfessionalAsset(user_id=caregiver, kind="avatar", media_type="image/jpeg",
                                     content=b"x", share_with_families=True))
            await db.commit()

        async def family_view():
            catalog = await self.call("GET", "/marketplace/caregivers")
            self.assertEqual(catalog.status_code, 200, catalog.text)
            asset = await self.call("GET", f"/marketplace/caregivers/{caregiver}/assets/avatar")
            return len(catalog.json()["items"]), asset.status_code

        async def own_status():
            profile = await self.call("GET", "/marketplace/profile", "caregiver")
            return profile.json()["profile"]["review_status"]

        self.assertEqual(await family_view(), (1, 200))
        self.assertIsNone(await own_status())
        self.on()
        self.assertEqual(await family_view(), (0, 404))
        self.assertEqual(await own_status(), "pending")
        start = {"caregiver_id": str(caregiver), "text": "Consulta", "client_id": str(uuid4())}
        self.assertEqual((await self.call("POST", "/marketplace/inquiries", json=start)).status_code, 404)
        await self.set_review(caregiver, "approved", STAMP)
        self.assertEqual(await family_view(), (1, 200))
        self.assertEqual(await own_status(), "approved")
        self.assertEqual((await self.call("POST", "/marketplace/inquiries", json=start)).status_code, 201)
        await self.set_review(caregiver, "suspended", LATER)
        self.assertEqual(await family_view(), (0, 404))
        self.assertEqual(await own_status(), "suspended")
        await self.set_review(caregiver, "approved", "2026-11-30T14:00:00+00:00")
        await self.notify(self.decision("caregiver_profile", caregiver))
        self.assertEqual(await family_view(), (0, 404))
        self.assertEqual(await own_status(), "removed")
        inbox = (await self.call("GET", "/marketplace/inquiries")).json()["items"]
        self.assertEqual(inbox[0]["other_name"], "Cuenta caregiver")

    async def set_review(self, caregiver, status, stamp):
        self.pages = {"marketplace/caregivers": {"items": [dict(
            caregiver_id=str(caregiver), display_name="Cuidadora", zone="Providencia", specialties=[],
            languages=[], rating_avg=None, reviews_count=0, status=status, updated_at=stamp)], "next_since": None}}
        await sync_once(self.feed_client(), self.sessions)

    def feed_client(self):
        def answer(request):
            path = request.url.path.split("integration/")[1]
            return httpx.Response(200, json=self.pages.get(path, {"items": []}))
        return ConsoleClient(httpx.MockTransport(answer))

    async def test_published_profile_is_sent_and_resent_only_when_it_changes(self):
        from app.integrations.console_outbound import send_pending_caregivers

        self.on()
        caregiver = self.users["caregiver"].id
        path = f"marketplace/caregivers/{caregiver}"
        self.answers[path] = (500, {"error": {"code": "INTERNAL_ERROR"}})
        await send_pending_caregivers()
        self.assertEqual([item[1] for item in self.sent], [path])
        self.answers[path] = (200, {"caregiver_id": str(caregiver), "status": "pending", "created": True})
        await send_pending_caregivers()
        await send_pending_caregivers()
        self.assertEqual(len(self.sent), 2)
        method, _, body = self.sent[-1]
        self.assertEqual(method, "PUT")
        submitted = body.pop("submitted_at")
        self.assertIsNotNone(datetime.fromisoformat(submitted).tzinfo)
        self.assertEqual(body, dict(
            caregiver_id=str(caregiver), display_name="Cuidadora ficticia", email="cuidadora@example.com",
            zone="Providencia", specialties=["Compañía", "Paseos", "Medicamentos"], languages=[],
            certifications_count=0, certifications_verified_count=0, rating_avg=None, reviews_count=0))
        async with self.sessions() as db:
            db.add(ProfessionalAsset(user_id=caregiver, kind="certificate", media_type="application/pdf",
                                     content=b"x", share_with_families=True))
            await db.commit()
        await send_pending_caregivers()
        self.assertEqual(self.sent[-1][2]["certifications_count"], 1)
        self.assertEqual(len(self.sent), 3)

    async def test_saving_a_published_profile_sends_it(self):
        self.on()
        caregiver = self.users["caregiver"].id
        payload = dict(display_name="Nombre nuevo", commune="Ñuñoa", introduction="Presentación de prueba.",
                       services="Compañía", availability="Tardes", years_experience=4, published=True, version=1)
        response = await self.call("PUT", "/marketplace/profile", "caregiver", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["profile"]["review_status"], "pending")
        self.assertEqual([item[1] for item in self.sent], [f"marketplace/caregivers/{caregiver}"])
        self.sent.clear()
        response = await self.call("PUT", "/marketplace/profile", "caregiver",
                                   json=payload | {"published": False, "version": 2})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.sent, [])

    # --- lo que la app lee ---

    async def test_feeds_accept_the_published_console_shapes(self):
        self.on()
        self.pages = {
            "content": {"items": [dict(id=str(uuid4()), type="joke", title="Chiste", body="Texto", tags=[],
                                       status="published", audio_url="http://inseguro.example/a.mp3",
                                       published_at=STAMP, updated_at=STAMP)], "next_since": None},
            "legal/current": {"items": [dict(doc_type="terms", version_id=str(uuid4()), semver="1.0.0",
                                             effective_date="2026-11-01", requires_reacceptance=True,
                                             content_md="# Términos")]},
            "plans": {"items": [
                dict(code="free", name="Gratis", is_paid=False, billing_unit="user", price_clp=0),
                dict(code="provider", name="Prestador", is_paid=True, billing_unit="provider", price_clp=None)]},
            "marketplace/products": {"items": [dict(
                id=str(uuid4()), name="Bastón", category="Movilidad", vendor="Tienda ficticia", price_clp=12990,
                external_url="https://tienda.example/baston", image_url="javascript:alert(1)",
                status="published", updated_at=STAMP)], "next_since": None},
        }
        await sync_once(self.feed_client(), self.sessions)
        content = (await self.call("GET", "/console-feed/content?kind=joke")).json()
        self.assertEqual((content[0]["title"], content[0]["audio_url"]), ("Chiste", ""))
        legal = (await self.call("GET", "/console-feed/legal")).json()
        self.assertEqual((legal[0]["document"], legal[0]["version"], legal[0]["content_md"]),
                         ("terms", "1.0.0", "# Términos"))
        plans = (await self.call("GET", "/console-feed/plans")).json()
        self.assertEqual([(plan["plan"], plan["name"], plan.get("price_clp")) for plan in plans],
                         [("free", "Gratis", 0), ("provider", "Prestador", None)])
        product = (await self.call("GET", "/console-feed/products")).json()[0]
        self.assertEqual((product["name"], product["vendor"], product["category"], product["price_clp"],
                          product["external_url"], product.get("image_url")),
                         ("Bastón", "Tienda ficticia", "Movilidad", 12990, "https://tienda.example/baston", None))
        self.settings.console_integration_enabled = False
        self.assertEqual((await self.call("GET", "/console-feed/products")).json(), [])

    async def test_terms_come_from_the_console_when_published(self):
        self.on()

        def legal(*documents):
            self.pages = {"legal/current": {"items": [dict(
                doc_type=kind, version_id=str(uuid4()), semver=version, effective_date="2026-11-01",
                requires_reacceptance=again, content_md=f"# {kind} {version}\n"
                "Este documento explica el uso de la cuenta y los datos del círculo. Solo pueden "
                "consultarlos quienes tienen un permiso vigente. Para ejercer tus derechos usa Soporte.")
                for kind, version, again in documents]}}
            return sync_once(self.feed_client(), self.sessions)

        async def current():
            response = await self.call("GET", "/terms/current")
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        await legal(("terms", "1.0.0", True), ("privacy", "1.0.0", True))
        terms = await current()
        self.assertTrue(terms["configured"] and terms["requires_acceptance"])
        self.assertEqual(terms["url"], "")
        self.assertLessEqual(len(terms["version"]), 64)
        self.assertEqual(sorted(item["document"] for item in terms["documents"]), ["privacy", "terms"])
        stale = await self.call("POST", "/terms/accept", json={"version": "otra"})
        self.assertEqual(stale.status_code, 409)
        accepted = await self.call("POST", "/terms/accept", json={"version": terms["version"]})
        self.assertEqual(accepted.status_code, 200)
        self.assertFalse((await current())["requires_acceptance"])
        self.assertIsNotNone((await current())["accepted_at"])
        await legal(("terms", "1.0.1", False), ("privacy", "1.0.0", True))
        self.assertFalse((await current())["requires_acceptance"])
        await legal(("terms", "2.0.0", True), ("privacy", "1.0.0", True))
        self.assertTrue((await current())["requires_acceptance"])
        self.pages = {"legal/current": {"items": [dict(
            doc_type="terms", version_id=str(uuid4()), semver="2.1", effective_date="2026-11-01",
            requires_reacceptance=True, content_md="Contenido de demostración")]}}
        await sync_once(self.feed_client(), self.sessions)
        self.assertTrue(all(doc["version"].startswith("agecare-app-") for doc in (await current())["documents"]))
        self.settings.console_integration_enabled = False
        self.assertTrue((await current())["configured"])


class ConsoleContractMigrationTests(unittest.TestCase):
    revision = "console_contract_20261201"

    def config(self, output=None):
        root = Path(__file__).resolve().parents[1]
        config = Config(str(root / "alembic.ini"), output_buffer=output)
        config.set_main_option("script_location", str(root / "alembic"))
        return config

    def test_goes_between_report_views_and_pending_feedback(self):
        script = ScriptDirectory.from_config(self.config())
        self.assertEqual(len(script.get_heads()), 1)
        self.assertEqual(script.get_revision(self.revision).down_revision, "subscriptions_20261202")
        self.assertEqual(script.get_revision("reminder_sync_20261202").down_revision, self.revision)

    def test_adds_only_removals_and_send_mark_and_guards_downgrade(self):
        settings = get_settings().model_copy(update={"database_url": "postgresql+asyncpg://u:p@localhost/x"})
        # fileConfig de Alembic desactivaría los registros que otras pruebas verifican.
        with patch("app.core.config.get_settings", return_value=settings), patch("logging.config.fileConfig"):
            up, down = StringIO(), StringIO()
            command.upgrade(self.config(up), f"subscriptions_20261202:{self.revision}", sql=True)
            command.downgrade(self.config(down), f"{self.revision}:subscriptions_20261202", sql=True)
        self.assertIn("CREATE TABLE moderation_removals", up.getvalue())
        self.assertIn("ADD COLUMN console_digest", up.getvalue())
        self.assertNotIn("DROP TABLE", up.getvalue())
        self.assertIn("RAISE EXCEPTION", down.getvalue())
        self.assertIn("DROP TABLE moderation_removals", down.getvalue())


if __name__ == "__main__":
    unittest.main()
