import json
import unittest
from datetime import date, datetime, timedelta, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4
from app.models.routine import RoutineActivity

from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
from pydantic import SecretStr
from sqlalchemy import JSON, create_engine, delete, func, inspect, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token
from app.features import fcm
from app.features.routine import SANTIAGO
from app.main import app
from app.models.enums import RoleType
from app.models.mobile_notices import DeviceToken, HelpAlert, ReminderSyncCredential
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
            self.assertEqual(await sender.send(client, "synthetic-token", "chat",
                                               {"group": "chat-fixture", "title": "Cuidadora Camila", "body": "hola"}), "accepted")
        self.assertEqual(len(oauth), 2)
        self.assertEqual(oauth[0]["scope"], fcm.SCOPE)
        self.assertEqual(len(messages), 5)
        chat = messages[-1]
        self.assertEqual(chat["data"], {"category": "chat", "group": "chat-fixture"})
        self.assertEqual(chat["android"]["notification"]["tag"], "chat-fixture")
        self.assertEqual(chat["android"]["notification"]["visibility"], "PRIVATE")
        self.assertEqual(chat["notification"], {"title": "Cuidadora Camila", "body": "hola"})
        self.assertEqual(chat["android"]["ttl"], "900s")
        self.assertEqual(messages[0]["data"], {"category": "help"})
        self.assertEqual(set(messages[0]["notification"]), {"title", "body"})
        for message in messages:
            self.assertEqual(message["android"]["priority"], "HIGH")
            if message is not chat:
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

    async def test_reminder_credential_hash_scope_calendar_roles_and_membership_loss(self):
        from app.models.medication import Medication, ScheduledDose
        prefix = "/api/v1/reminder-sync"
        pid = str(self.patient.id)
        async with self.sessions() as db:
            plan = Medication(patient_id=self.patient.id, author_id=self.users["family"],
                client_id=uuid4(), request_hash="x", name="Privado", dose="Privado",
                instructions="Privado", times=["08:00"], days_of_week=[0],
                start_date=date(2100, 1, 1))
            db.add(plan)
            await db.flush()
            db.add(ScheduledDose(patient_id=self.patient.id, medication_id=plan.id,
                plan_version=plan.version, name="Privado", dose="Privado", instructions="Privado",
                scheduled_at=self.now + timedelta(hours=50)))
            await db.commit()
        issued = await self.api("POST", prefix + "/credential", "elder")
        self.assertEqual(issued.status_code, 200, issued.text)
        token = issued.json()["token"]
        async with self.sessions() as db:
            row = await db.get(ReminderSyncCredential, self.families["elder"])
            self.assertNotEqual(row.token_hash, token)
            self.assertEqual(len(row.token_hash), 64)
        headers = {"Authorization": "Bearer " + token}
        foreign = str(uuid4())
        payload = {"circles": [{"id": pid}, {"id": foreign}]}
        calendar = await self.client.post(prefix + "/calendar", headers=headers, json=payload)
        self.assertEqual(calendar.status_code, 200, calendar.text)
        self.assertEqual(calendar.json()["unavailable"], [foreign])
        entries = calendar.json()["circles"][pid]["entries"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "dose")
        self.assertEqual(set(entries[0]), {"id", "kind", "at"})
        self.assertNotIn("Privado", calendar.text)
        self.assertEqual((await self.api("GET", self.path + "/reminders", "elder")).json()["entries"], [])
        self.assertEqual((await self.client.post(prefix + "/calendar", headers=headers, json=payload)).status_code, 429)
        self.assertEqual((await self.client.get("/api/v1/users/me", headers=headers)).status_code, 401)
        self.assertEqual((await self.client.post(prefix + "/credential", headers=headers)).status_code, 401)
        self.assertEqual((await self.api("POST", prefix + "/calendar", "elder", json=payload)).status_code, 401)
        doctor = (await self.api("POST", prefix + "/credential", "doctor")).json()["token"]
        denied = await self.client.post(prefix + "/calendar", headers={"Authorization": "Bearer " + doctor}, json=payload)
        self.assertEqual(denied.json(), {"circles": {}, "unavailable": [pid, foreign]})
        async with self.sessions() as db:
            await db.execute(delete(PatientMember).where(PatientMember.user_id == self.users["elder"]))
            await db.execute(update(ReminderSyncCredential).values(read_after=None))
            await db.commit()
        removed = await self.client.post(prefix + "/calendar", headers=headers, json=payload)
        self.assertEqual(removed.json(), {"circles": {}, "unavailable": [pid, foreign]})

    async def test_agenda_push_filters_legacy_devices_and_contains_only_a_hint(self):
        prefix = "/api/v1/notifications/push"
        legacy, capable = "fixture-legacy-device-1", "fixture-capable-device-2"
        with patch("app.features.push.get_sender", return_value=object()):
            for token, extra in [(legacy, {}), (capable, {"agenda_sync": True})]:
                result = await self.api("POST", prefix + "/devices", "elder",
                    json={"platform": "android", "token": token, **extra})
                self.assertEqual(result.status_code, 200, result.text)
        sent = []

        async def receive(request):
            if str(request.url) == fcm.TOKEN_URL:
                return httpx.Response(200, json={"access_token": "fixture", "expires_in": 3600})
            sent.append(json.loads(request.content)["message"])
            return httpx.Response(200, json={})

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        sender = fcm.FcmSender("synthetic-qa", "service@example.invalid", key, httpx.MockTransport(receive))
        with patch.object(fcm, "get_sender", return_value=sender):
            async with self.sessions() as db:
                self.assertEqual(await fcm.deliver_mobile(db, [self.users["elder"]], fcm.AGENDA_CHANGED), 1)
        self.assertEqual([message["token"] for message in sent], [capable])
        self.assertEqual(sent[0]["data"], {"category": "agenda_changed"})
        self.assertEqual(sent[0]["android"], {
            "priority": "HIGH", "ttl": "600s", "collapse_key": "agenda_changed",
        })
        self.assertNotIn("notification", sent[0])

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
            preview = sender.await_args.kwargs["payload_for"](None)
            self.assertIn("Adulto mayor", preview["title"])
            self.assertIn("Pidió ayuda", preview["body"])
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

    async def test_help_unsent_expires_for_receivers_but_sender_can_retry(self):
        request = {"client_id": str(uuid4())}
        url = self.path + "/help-alerts"
        with patch("app.features.help_alerts.deliver_mobile", new_callable=AsyncMock, side_effect=[0, 1]) as send:
            await self.api("POST", url, "elder", json=request)
            async with self.sessions() as db:
                # Also represents older rows backfilled with sent_at NULL.
                row = await db.scalar(select(HelpAlert))
                row.created_at = self.now - timedelta(minutes=16)
                row.sent_at = None
                await db.commit()
            detail_url = f"/api/v1/help-alerts/{row.id}"
            detail = (await self.api("GET", detail_url, "family")).json()
            self.assertEqual(detail["state"], "expired")
            self.assertFalse(detail["can_respond"])
            refused = await self.api("POST", detail_url + "/attend", "family")
            self.assertEqual(refused.json()["state"], "expired")
            self.assertFalse(refused.json()["by_me"])
            feed = (await self.api("GET", "/api/v1/notifications", "family")).json()["items"]
            notice = next(item for item in feed if item["key"] == f"help:{row.id}")
            self.assertFalse(notice["help_response"])
            self.assertEqual(notice["view"], "chat")
            retry = await self.api("POST", url, "elder", json=request)
            self.assertEqual(retry.json()["devices_accepted"], 1)
            self.assertEqual(send.await_count, 2)
            reopened = (await self.api("GET", detail_url, "family")).json()
            self.assertEqual(reopened["state"], "pending")
            self.assertTrue(reopened["can_respond"])

    async def test_help_unsent_can_be_answered_from_inbox_without_resending(self):
        request = {"client_id": str(uuid4())}
        url = self.path + "/help-alerts"
        with patch("app.features.help_alerts.deliver_mobile", new_callable=AsyncMock, return_value=0) as send:
            await self.api("POST", url, "elder", json=request)
            async with self.sessions() as db:
                row = await db.scalar(select(HelpAlert))
            detail = await self.api("GET", f"/api/v1/help-alerts/{row.id}", "family")
            self.assertTrue(detail.json()["can_respond"])
            result = await self.api("POST", f"/api/v1/help-alerts/{row.id}/attend", "family")
            self.assertEqual(result.json()["state"], "attended")
            await self.api("POST", url, "elder", json=request)
            self.assertEqual(send.await_count, 1)

    async def test_help_retry_after_sixteen_minutes_still_sends(self):
        from app.features import help_alerts
        url = self.path + "/help-alerts"
        request = {"client_id": str(uuid4())}
        with patch("app.features.help_alerts.deliver_mobile", new_callable=AsyncMock, side_effect=[0, 1]) as send:
            await self.api("POST", url, "elder", json=request)
            async with self.sessions() as db:
                await db.execute(update(HelpAlert).values(created_at=self.now - timedelta(minutes=16)))
                await db.commit()
            result = await self.api("POST", url, "elder", json=request)
        self.assertEqual(result.json()["devices_accepted"], 1)
        self.assertEqual(send.await_count, 2)
        status = (await self.api("GET", url + "/mine/" + request["client_id"], "elder")).json()
        self.assertEqual(status["state"], "pending")
        async with self.sessions() as db:
            row = await db.scalar(select(HelpAlert))
            self.assertIsNotNone(row.sent_at)
            device = DeviceToken(user_id=self.users["family"], family_id=self.families["family"],
                token_hash=uuid4().hex, token="synthetic-late-retry", platform="android", help_ring=True)
            db.add(device)
            await db.commit()
        ticket = {"ticket": help_alerts._cipher().encrypt(
            row.id.bytes + device.id.bytes + device.family_id.bytes).decode()}
        ring = "/api/v1/help-alerts/ring/validate"
        self.assertEqual((await self.client.post(ring, json=ticket)).status_code, 200)
        async with self.sessions() as db:
            await db.execute(update(HelpAlert).values(sent_at=self.now - timedelta(seconds=61)))
            await db.commit()
        self.assertEqual((await self.client.post(ring, json=ticket)).status_code, 404)
        detail = await self.api("GET", f"/api/v1/help-alerts/{row.id}", "family")
        self.assertTrue(detail.json()["can_respond"])
        async with self.sessions() as db:
            await db.execute(update(HelpAlert).values(sent_at=self.now - timedelta(minutes=16)))
            await db.commit()
        self.assertEqual((await self.api("GET", f"/api/v1/help-alerts/{row.id}", "family")).json()["state"], "expired")
        feed = (await self.api("GET", "/api/v1/notifications", "family")).json()["items"]
        self.assertFalse(next(item for item in feed if item["key"] == f"help:{row.id}")["help_response"])

    async def test_help_response_window_starts_at_accepted_send_and_lasts_fifteen_minutes(self):
        request = {"client_id": str(uuid4())}
        with patch("app.features.help_alerts.deliver_mobile", new_callable=AsyncMock, return_value=1):
            await self.api("POST", self.path + "/help-alerts", "elder", json=request)
        async with self.sessions() as db:
            await db.execute(update(HelpAlert).values(created_at=self.now - timedelta(minutes=5)))
            await db.commit()
            row = await db.scalar(select(HelpAlert))
        status = self.path + "/help-alerts/mine/" + request["client_id"]
        self.assertEqual((await self.api("GET", status, "elder")).json()["state"], "pending")
        async with self.sessions() as db:
            await db.execute(update(HelpAlert).values(sent_at=self.now - timedelta(minutes=5)))
            await db.commit()
        detail = await self.api("GET", f"/api/v1/help-alerts/{row.id}", "family")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertTrue(detail.json()["can_respond"])
        self.assertEqual(detail.json()["patient_id"], str(self.patient.id))
        self.assertEqual((await self.api("POST", f"/api/v1/help-alerts/{row.id}/attend", "family")).json()["state"], "attended")

    async def test_help_closed_inbox_keeps_chat_and_detail_is_authorized(self):
        with patch("app.features.help_alerts.deliver_mobile", new_callable=AsyncMock, return_value=1):
            await self.api("POST", self.path + "/help-alerts", "elder", json={"client_id": str(uuid4())})
        async with self.sessions() as db:
            row = await db.scalar(select(HelpAlert))
            row.cancelled_at = self.now
            await db.commit()
        feed = (await self.api("GET", "/api/v1/notifications", "family")).json()["items"]
        notice = next(item for item in feed if item["key"] == f"help:{row.id}")
        self.assertFalse(notice.get("help_response", False))
        self.assertEqual(notice["view"], "chat")
        detail = await self.api("GET", f"/api/v1/help-alerts/{row.id}", "family")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["state"], "cancelled")
        self.assertFalse(detail.json()["can_respond"])
        self.assertEqual((await self.api("GET", f"/api/v1/help-alerts/{row.id}", "outsider")).status_code, 403)
        async with self.sessions() as db:
            await db.execute(update(HelpAlert).values(cancelled_at=None,
                attended_at=self.now, attended_by=self.users["family"]))
            await db.commit()
        detail = await self.api("GET", f"/api/v1/help-alerts/{row.id}", "family")
        self.assertEqual(detail.json()["state"], "attended")
        self.assertFalse(detail.json()["can_respond"])
        feed = (await self.api("GET", "/api/v1/notifications", "family")).json()["items"]
        self.assertFalse(next(item for item in feed if item["key"] == f"help:{row.id}")["help_response"])

    async def test_help_doctor_opt_in_ring_scope_and_response(self):
        from app.features import help_alerts

        url = self.path + "/help-alerts"
        settings = url + "/receivers"
        initial = await self.api("GET", settings, "family")
        doctor = initial.json()["items"][0]
        self.assertFalse(doctor["enabled"])
        preference = settings + "/" + doctor["id"]
        self.assertEqual((await self.api("PUT", preference, "caregiver", json={"enabled": True})).status_code, 403)
        self.assertEqual((await self.api("PUT", preference, "family", json={"enabled": True})).status_code, 204)
        self.assertTrue((await self.api("GET", "/api/v1/notifications/push/config?help_alerts=true", "doctor")).json()["help_eligible"])
        request = {"client_id": str(uuid4())}
        with patch.object(help_alerts, "deliver_mobile", new_callable=AsyncMock, return_value=2) as send:
            self.assertEqual((await self.api("POST", url, "elder", json=request)).json(), {"recipients": 3, "devices_accepted": 2})
            self.assertEqual(set(send.await_args.args[1]), {self.users[r] for r in ("family", "caregiver", "doctor")})
        doctor_feed = (await self.api("GET", "/api/v1/notifications", "doctor")).json()["items"]
        self.assertEqual([item["view"] for item in doctor_feed if item["key"].startswith("help:")],
                         ["help"])
        async with self.sessions() as db:
            row = await db.scalar(select(HelpAlert))
            device = DeviceToken(user_id=self.users["doctor"], family_id=self.families["doctor"],
                token="synthetic-doctor-device", token_hash="fixture", platform="android", help_ring=True)
            db.add(device)
            await db.commit()
        ring = "/api/v1/help-alerts/ring/validate"
        ticket = {"ticket": help_alerts._cipher().encrypt(row.id.bytes + device.id.bytes + device.family_id.bytes).decode()}
        self.assertEqual((await self.client.post(ring, json=ticket)).json()["owner"], str(self.users["doctor"]))
        response = f"/api/v1/help-alerts/{row.id}/attend"
        self.assertEqual((await self.api("POST", response, "outsider")).status_code, 403)
        status = url + "/mine/" + request["client_id"]
        self.assertEqual((await self.api("GET", status, "elder")).json()["state"], "pending")
        self.assertTrue((await self.api("POST", response, "doctor")).json()["by_me"])
        self.assertFalse((await self.api("POST", response, "family")).json()["by_me"])
        self.assertEqual((await self.api("GET", status, "elder")).json()["state"], "attended")
        self.assertEqual((await self.client.post(ring, json=ticket)).status_code, 404)
        self.assertEqual((await self.api("PUT", preference, "family", json={"enabled": False})).status_code, 204)
        self.assertEqual((await self.api("POST", response, "doctor")).status_code, 403)
        async with self.sessions() as db:
            await db.execute(update(HelpAlert).values(attended_by=None, attended_at=None,
                sent_at=self.now - timedelta(minutes=16)))
            await db.commit()
        self.assertEqual((await self.api("POST", response, "family")).json()["state"], "expired")
        self.assertEqual((await self.client.post(ring, json=ticket)).status_code, 404)
        with patch.object(help_alerts, "deliver_mobile", new_callable=AsyncMock, return_value=0):
            cancelled = str(uuid4())
            self.assertEqual((await self.api("POST", url, "elder", json={"client_id": cancelled})).status_code, 200)
        self.assertEqual((await self.api("POST", url + "/mine/" + cancelled + "/cancel", "elder")).json()["state"], "cancelled")

    async def test_help_rejects_removed_member_and_revoked_device_session(self):
        from app.features import help_alerts

        url = self.path + "/help-alerts"
        request_id = str(uuid4())
        with patch.object(help_alerts, "deliver_mobile", new_callable=AsyncMock, return_value=1):
            await self.api("POST", url, "elder", json={"client_id": request_id})
        async with self.sessions() as db:
            row = await db.scalar(select(HelpAlert))
            devices = {}
            for role in ("family", "caregiver"):
                device = DeviceToken(user_id=self.users[role], family_id=self.families[role],
                    token_hash=uuid4().hex, token="synthetic-help-" + role,
                    platform="android", help_ring=True)
                db.add(device)
                devices[role] = device
            await db.commit()
        tickets = {role: {"ticket": help_alerts._cipher().encrypt(
            row.id.bytes + device.id.bytes + device.family_id.bytes).decode()}
            for role, device in devices.items()}
        ring = "/api/v1/help-alerts/ring/validate"
        for ticket in tickets.values():
            self.assertEqual((await self.client.post(ring, json=ticket)).status_code, 200)
        async with self.sessions() as db:
            await db.execute(delete(PatientMember).where(
                PatientMember.patient_id == self.patient.id,
                PatientMember.user_id == self.users["caregiver"]))
            await db.execute(update(RefreshSession).where(
                RefreshSession.family_id == self.families["family"]).values(revoked_at=self.now))
            await db.commit()
        for ticket in tickets.values():
            self.assertEqual((await self.client.post(ring, json=ticket)).status_code, 404)
        self.assertEqual((await self.api("POST", f"/api/v1/help-alerts/{row.id}/attend",
            "caregiver")).status_code, 403)
        self.assertEqual((await self.api("POST", f"/api/v1/help-alerts/{row.id}/attend",
            "family")).status_code, 401)
        self.assertEqual((await self.api("GET", url + "/mine/" + request_id,
            "outsider")).status_code, 403)

    async def test_help_keeps_legacy_push_and_adds_data_only_for_capable_device(self):
        from app.features import help_alerts

        legacy, capable = "legacy-help-device", "capable-help-device"
        async with self.sessions() as db:
            for role, token, support in [("family", legacy, False), ("caregiver", capable, True)]:
                db.add(DeviceToken(user_id=self.users[role], family_id=self.families[role],
                    token_hash=uuid4().hex, token=token, platform="android", help_ring=support))
            await db.commit()
        messages = []

        async def receive(request):
            if str(request.url) == fcm.TOKEN_URL:
                return httpx.Response(200, json={"access_token": "fixture", "expires_in": 3600})
            messages.append(json.loads(request.content)["message"])
            return httpx.Response(200, json={})

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        sender = fcm.FcmSender("synthetic-qa", "service@example.invalid", key, httpx.MockTransport(receive))
        with patch.object(fcm, "get_sender", return_value=sender), patch.object(help_alerts, "get_sender", return_value=sender), patch.object(help_alerts, "AsyncSessionLocal", self.sessions):
            result = await self.api("POST", self.path + "/help-alerts", "elder", json={"client_id": str(uuid4())})
        self.assertEqual(result.json(), {"recipients": 2, "devices_accepted": 2})
        original = [m for m in messages if m["data"]["category"] == "help"]
        self.assertEqual({m["token"] for m in original}, {legacy, capable})
        self.assertTrue(all(set(m["data"]) == {"category"} and m["android"]["ttl"] == "3600s" for m in original))
        extra = [m for m in messages if m["data"]["category"] == "help_ring"]
        self.assertEqual([m["token"] for m in extra], [capable])
        self.assertNotIn("notification", extra[0])
        self.assertEqual(extra[0]["android"]["ttl"], "60s")
        self.assertEqual((await self.client.post("/api/v1/help-alerts/ring/validate",
            json={"ticket": extra[0]["data"]["ticket"]})).status_code, 200)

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
        reminders = (await self.api("GET", self.path + "/reminders", "elder")).json()
        times = reminders["times"]
        self.assertEqual([datetime.fromisoformat(value).astimezone(SANTIAGO).hour for value in times], [9, 10])
        self.assertEqual([entry["kind"] for entry in reminders["entries"]], ["control", "activity"])
        self.assertEqual(reminders["entries"][1]["id"], activity_id)
        self.assertNotIn("Paseo QA", str(reminders["entries"]))
        self.assertTrue(reminders["can_receive_medication_reminders"])
        async with self.sessions() as db:
            activity = await db.get(RoutineActivity, UUID(activity_id))
            activity.scheduled_at = self.now - timedelta(minutes=2)
            await db.commit()
        watched = (await self.api("GET", self.path + "/reminders?tracked=" + activity_id, "elder")).json()
        self.assertEqual([entry["id"] for entry in watched["entries"] if entry["kind"] == "activity"], [activity_id])
        status = self.path + f"/activities/{activity_id}/status"
        with patch("app.features.routine.notify_members", new_callable=AsyncMock) as notify:
            await self.api("PATCH", status, "elder", json={"status": "done", "version": 1})
            updated = (await self.api("GET", self.path + "/reminders?tracked=" + activity_id, "elder")).json()
            self.assertNotIn(activity_id, {entry["id"] for entry in updated["entries"]})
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
