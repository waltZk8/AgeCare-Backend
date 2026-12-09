"""HTTP pairing and revocation checks against a private SQLite database."""
import base64
import hmac
import logging
import unittest
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
from alembic import command
from alembic.config import Config
from sqlalchemy import JSON, event, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.core.exceptions import AppError
from app.core.rate_limit import _hits
from app.core.security import create_access_token, hash_password, verify_password
from app.features import elder_pairing
from app.main import app
from app.models.elder_pairing import ElderDevicePairing, ElderPairing
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.product import PushSubscription, RefreshSession
from app.models.user import User


class ElderPairingTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = "FicticiaPass123!"
        cls.password_hash = hash_password(cls.password)

    async def asyncSetUp(self):
        _hits.clear()
        self.addCleanup(_hits.clear)
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(self.engine.dispose)

        @event.listens_for(self.engine.sync_engine, "connect")
        def foreign_keys(connection, _):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        original_types = {key: Patient.__table__.c[key].type for key in ("conditions", "extra")}
        for key, original in original_types.items():
            self.addCleanup(setattr, Patient.__table__.c[key], "type", original)
            Patient.__table__.c[key].type = JSON()

        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)

        async def database():
            async with self.sessions() as db:
                try:
                    yield db
                except Exception:
                    await db.rollback()
                    raise

        saved_overrides = app.dependency_overrides.copy()

        def restore_overrides():
            app.dependency_overrides.clear()
            app.dependency_overrides.update(saved_overrides)

        self.addCleanup(restore_overrides)
        app.dependency_overrides[get_db] = database
        throttle_patch = patch.object(elder_pairing, "_redeem_throttle", elder_pairing._RedeemThrottle())
        throttle_patch.start()
        self.addCleanup(throttle_patch.stop)
        for name in ("_device_throttle", "_claim_throttle", "_poll_throttle"):
            throttle = getattr(elder_pairing, name)
            self.enterContext(patch.object(elder_pairing, name, elder_pairing._RedeemThrottle(throttle.per_minute)))
        self.client = self.http("192.0.2.10")
        self.addAsyncCleanup(self.client.aclose)

        async with self.sessions() as db:
            self.owner = self.user("owner", RoleType.FAMILY)
            self.relative = self.user("relative", RoleType.FAMILY)
            self.caregiver = self.user("caregiver", RoleType.CAREGIVER)
            self.outsider = self.user("outsider", RoleType.FAMILY)
            db.add_all([self.owner, self.relative, self.caregiver, self.outsider])
            self.patient = await self.add_patient(db, self.owner)
            self.foreign_patient = await self.add_patient(db, self.outsider)
            db.add_all([
                PatientMember(patient_id=self.patient.id, user_id=self.relative.id, role=RoleType.FAMILY, is_owner=False),
                PatientMember(patient_id=self.patient.id, user_id=self.caregiver.id, role=RoleType.CAREGIVER, is_owner=False),
            ])
            await db.commit()

    def http(self, ip):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(ip, 12345)), base_url="http://testserver",
        )

    def user(self, local, role):
        return User(
            id=uuid4(), full_name="Cuenta ficticia", email=f"{local}@example.com",
            password_hash=self.password_hash, profile_role=role, email_verified=True,
        )

    async def add_patient(self, db, owner):
        patient = Patient(
            id=uuid4(), full_name="Persona ficticia", birth_date=date(1950, 1, 1),
            conditions=[], notes="Marca de prueba clínica",
        )
        db.add(patient)
        await db.flush()
        db.add(PatientMember(patient_id=patient.id, user_id=owner.id, role=RoleType.FAMILY, is_owner=True))
        return patient

    def headers(self, user):
        return {"Authorization": "Bearer " + create_access_token(user.id)}

    def path(self, patient=None):
        patient_id = self.patient.id if patient is None else getattr(patient, "id", patient)
        return f"/api/v1/patients/{patient_id}/elder-pairings"

    async def create(self, *, user=None, patient=None):
        return await self.client.post(self.path(patient), headers=self.headers(user or self.owner))

    async def current(self, *, user=None, patient=None):
        return await self.client.get(self.path(patient) + "/current", headers=self.headers(user or self.owner))

    async def cancel(self, *, user=None, patient=None):
        return await self.client.delete(self.path(patient) + "/current", headers=self.headers(user or self.owner))

    async def make_code(self, **kwargs):
        response = await self.create(**kwargs)
        self.assertEqual(response.status_code, 201)
        return response.json()

    @staticmethod
    def secret(code):
        return parse_qs(urlsplit(code["link"]).query)["c"][0]

    async def redeem(self, code, *, client=None, headers=None, **fields):
        return await (client or self.client).post(
            "/api/v1/elder-pairings/redeem", json={"code": code, **fields}, headers=headers,
        )

    async def me(self, session):
        return await self.client.get(
            "/api/v1/users/me", headers={"Authorization": "Bearer " + session["access_token"]},
        )

    async def refresh(self, session):
        return await self.client.post("/api/v1/auth/refresh", json={"refresh_token": session["refresh_token"]})

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        error = dict(response.json()["error"])
        self.assertTrue(error.pop("request_id"))
        self.assertEqual(error["code"], code)
        return error

    def assert_invalid(self, response):
        self.assertEqual(self.assert_error(response, 400, "INVALID_PAIRING"), {
            "code": "INVALID_PAIRING", "message": "Código inválido o vencido", "details": None,
        })

    async def test_only_family_owner_may_create_read_or_cancel(self):
        baseline = None
        for user, patient in (
            (self.relative, self.patient), (self.caregiver, self.patient),
            (self.outsider, self.patient), (self.owner, self.foreign_patient),
            (self.owner, uuid4()),
        ):
            for action in (self.create, self.current, self.cancel):
                with self.subTest(role=user.profile_role, action=action.__name__):
                    error = self.assert_error(await action(user=user, patient=patient), 404, "NOT_FOUND")
                    baseline = baseline or error
                    self.assertEqual(error, baseline)
        self.assert_error(await self.client.post(self.path()), 401, "UNAUTHORIZED")
        self.assertEqual((await self.create()).status_code, 201)

    async def device(self):
        response = await self.client.post("/api/v1/elder-pairings/device")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    async def claim(self, code, user=None):
        return await self.client.post(self.path() + "/claim", headers=self.headers(user or self.owner),
                                      json={"claim_code": code})

    async def poll(self, token):
        return await self.client.post("/api/v1/elder-pairings/device/poll", json={"poll_token": token})

    async def test_device_claim_and_private_single_use_session(self):
        device = await self.device()
        url = urlsplit(device["qr_link"])
        self.assertEqual((url.scheme, url.netloc), ("agecare", "elder-join"))
        code = parse_qs(url.query)["c"][0]
        token = device["poll_token"]
        self.assertEqual((await self.poll(token)).json(), {"status": "pending"})
        async with self.sessions() as db:
            row = await db.scalar(select(ElderDevicePairing))
            self.assertIsNone(row.patient_id)
            for kind, raw, stored in (("device-claim", code, row.claim_hash),
                                      ("device-poll", token, row.poll_hash),
                                      ("device-short", device["short_code"], row.short_hash)):
                self.assertTrue(hmac.compare_digest(elder_pairing._digest(elder_pairing._pairing_key(), kind, raw), stored))
        self.assert_invalid(await self.claim(token))
        self.assertEqual((await self.claim(code)).json(), {"message": "Adulto mayor añadido al círculo"})
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(RefreshSession)), 0)
        for public in (code, device["short_code"]):
            self.assert_invalid(await self.claim(public))
            self.assert_invalid(await self.poll(public))
            self.assert_invalid(await self.redeem(public))
        result = await self.poll(token)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json()["status"], "claimed")
        self.assertEqual((await self.me(result.json())).status_code, 200)
        self.assertEqual((await self.poll(token)).json(), {"status": "consumed"})

    async def test_device_claim_owner_and_reconnection(self):
        first, second = await self.device(), await self.device()
        code = first["short_code"]
        self.assertEqual((await self.client.post(self.path() + "/claim", json={"claim_code": code})).status_code, 401)
        for user in (self.outsider, self.relative, self.caregiver):
            self.assert_error(await self.claim(code, user), 404, "NOT_FOUND")
        self.assertEqual((await self.claim(code)).status_code, 200)
        self.assertEqual((await self.claim(second["short_code"])).status_code, 200)
        self.assertEqual((await self.poll(first["poll_token"])).json(), {"status": "expired"})
        session = (await self.poll(second["poll_token"])).json()
        third = await self.device()
        self.assertEqual((await self.claim(third["short_code"])).status_code, 200)
        self.assertEqual((await self.me(session)).status_code, 401)
        self.assertEqual((await self.poll(third["poll_token"])).json()["user_id"], session["user_id"])

    async def test_device_claim_rejects_standard_elder(self):
        async with self.sessions() as db:
            elder = self.user("existing", RoleType.ELDER)
            db.add(elder)
            await db.flush()
            db.add(PatientMember(patient_id=self.patient.id, user_id=elder.id, role=RoleType.ELDER))
            await db.commit()
        device = await self.device()
        self.assert_error(await self.claim(device["short_code"]), 409, "ELDER_ALREADY_LINKED")
        self.assertEqual((await self.poll(device["poll_token"])).json(), {"status": "pending"})

    async def test_device_expiry_before_and_after_claim(self):
        first, second = await self.device(), await self.device()
        self.assertEqual((await self.claim(first["short_code"])).status_code, 200)
        with patch.object(elder_pairing, "_now", return_value=datetime.fromisoformat(second["expires_at"])):
            self.assert_invalid(await self.claim(second["short_code"]))
            for device in (first, second):
                self.assertEqual((await self.poll(device["poll_token"])).json(), {"status": "expired"})

    async def test_claim_and_backup_share_owner_hourly_limit(self):
        for _ in range(4):
            self.assertEqual((await self.create()).status_code, 201)
        device = await self.device()
        self.assertEqual((await self.claim(device["short_code"])).status_code, 200)
        self.assert_error(await self.create(), 429, "RATE_LIMITED")
        another = await self.device()
        self.assert_error(await self.claim(another["short_code"]), 429, "RATE_LIMITED")
        self.assertEqual((await self.poll(another["poll_token"])).json(), {"status": "pending"})

    async def test_removed_elder_cannot_collect_claimed_session(self):
        device = await self.device()
        self.assertEqual((await self.claim(device["short_code"])).status_code, 200)
        route = f"/api/v1/patients/{self.patient.id}/members/elder"
        self.assertEqual((await self.client.delete(route, headers=self.headers(self.owner))).status_code, 204)
        self.assertEqual((await self.poll(device["poll_token"])).json(), {"status": "expired"})

    async def test_device_and_poll_independent_rate_limits(self):
        with patch.object(elder_pairing._device_throttle, "per_minute", 1), patch.object(
            elder_pairing._poll_throttle, "per_minute", 1
        ):
            device = await self.device()
            self.assert_error(await self.client.post("/api/v1/elder-pairings/device"), 429, "RATE_LIMITED")
            self.assertEqual((await self.poll(device["poll_token"])).status_code, 200)
            self.assert_error(await self.poll(device["poll_token"]), 429, "RATE_LIMITED")

    async def test_flags_precede_auth_and_disabled_does_not_consume_a_code(self):
        code = await self.make_code()
        disabled = get_settings().model_copy(update={"elder_pairing_enabled": False})
        with patch.object(elder_pairing, "get_settings", return_value=disabled):
            for response in (
                await self.client.post(self.path()),
                await self.client.get(self.path() + "/current"),
                await self.client.delete(self.path() + "/current"),
                await self.redeem(self.secret(code)),
            ):
                self.assert_error(response, 404, "PAIRING_DISABLED")
        self.assertEqual((await self.redeem(self.secret(code))).status_code, 200)

    async def test_uses_dedicated_hmac_and_status_excludes_codes(self):
        settings = get_settings().model_copy(update={"elder_pairing_ttl_minutes": 7})
        with self.assertLogs("agecare.elder_pairing", level=logging.INFO) as audit:
            with patch.object(elder_pairing, "get_settings", return_value=settings):
                response = await self.create()
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            code = response.json()
            self.assertEqual(set(code), {"pairing_id", "link", "short_code", "expires_at"})
            secret = self.secret(code)
            short = code["short_code"]
            self.assertRegex(short, r"^[0-9]{12}$")
            self.assertEqual(len(base64.urlsafe_b64decode(secret + "=")), 32)
            self.assertTrue(code["link"].startswith("agecare://pair?c="))
            current = await self.current()
        self.assertEqual(current.headers["Cache-Control"], "no-store")
        self.assertEqual(current.json(), {
            "status": "pending", "expires_at": code["expires_at"], "redeemed_at": None,
        })
        async with self.sessions() as db:
            row = await db.get(ElderPairing, UUID(code["pairing_id"]))
            key = hmac.digest(settings.jwt_secret.encode(), b"agecare/elder-pairing/v1", "sha256")
            self.assertEqual(row.secret_hash, hmac.digest(key, b"qr\0" + secret.encode(), "sha256").hex())
            self.assertEqual(row.short_hash, hmac.digest(key, b"short\0" + short.encode(), "sha256").hex())
            self.assertEqual(row.expires_at - row.created_at, timedelta(minutes=7))
            self.assertNotIn(secret, repr(vars(row)))
            self.assertNotIn(short, repr(vars(row)))
        self.assertNotIn(secret, " ".join(audit.output))
        self.assertNotIn(short, " ".join(audit.output))

    async def test_configured_pepper_replaces_jwt_derivation(self):
        from pydantic import SecretStr

        pepper = "synthetic-pairing-key-used-by-tests-only"
        settings = get_settings().model_copy(update={"pairing_pepper": SecretStr(pepper)})
        with patch.object(elder_pairing, "get_settings", return_value=settings):
            code = await self.make_code()
            async with self.sessions() as db:
                stored = await db.get(ElderPairing, UUID(code["pairing_id"]))
                self.assertEqual(stored.secret_hash, hmac.digest(
                    pepper.encode(), b"qr\0" + self.secret(code).encode(), "sha256",
                ).hex())
            self.assertEqual((await self.redeem(self.secret(code))).status_code, 200)

    async def _expire(self, code):
        async with self.sessions() as db:
            await db.execute(update(ElderPairing).where(ElderPairing.id == UUID(code["pairing_id"]))
                .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
            await db.commit()

    async def test_creation_cancels_an_expired_pairing_and_enforces_partial_index(self):
        first = await self.make_code()
        await self._expire(first)
        self.assertEqual((await self.current()).json()["status"], "expired")
        second = await self.make_code()
        self.assert_invalid(await self.redeem(self.secret(first)))
        async with self.sessions() as db:
            first_row = await db.get(ElderPairing, UUID(first["pairing_id"]))
            self.assertIsNotNone(first_row.cancelled_at)
            active = await db.get(ElderPairing, UUID(second["pairing_id"]))
            self.assertIsNone(active.cancelled_at)
            db.add(ElderPairing(
                patient_id=self.patient.id, created_by=self.owner.id,
                secret_hash="d" * 64, short_hash="e" * 64,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            ))
            with self.assertRaises(IntegrityError):
                await db.commit()

    async def test_invalid_codes_are_indistinguishable_and_never_log_secrets(self):
        with self.assertLogs("agecare.elder_pairing", level=logging.INFO) as audit:
            expired = await self.make_code()
            await self._expire(expired)
            self.assert_invalid(await self.redeem(self.secret(expired)))

            cancelled = await self.make_code()
            self.assertEqual((await self.cancel()).status_code, 204)
            self.assertEqual((await self.current()).json(), {
                "status": "none", "expires_at": None, "redeemed_at": None,
            })
            self.assert_invalid(await self.redeem(cancelled["short_code"]))

            used = await self.make_code()
            self.assertEqual((await self.redeem(self.secret(used))).status_code, 200)
            self.assert_invalid(await self.redeem(used["short_code"]))

            archived = await self.make_code()
            response = await self.client.post(
                f"/api/v1/patients/{self.patient.id}/archive",
                headers=self.headers(self.owner), json={"version": 1},
            )
            self.assertEqual(response.status_code, 200)
            self.assert_invalid(await self.redeem(self.secret(archived)))
            self.assert_error(await self.create(), 404, "NOT_FOUND")
            self.assert_invalid(await self.redeem("z" * 43))
        output = "\n".join(audit.output)
        for code in (expired, cancelled, used, archived):
            self.assertNotIn(self.secret(code), output)
            self.assertNotIn(code["short_code"], output)
        self.assertEqual(output.count("elder_pairing_rejected"), 5)
        self.assertNotIn("Marca de prueba clínica", output)

    async def test_qr_creates_an_assisted_user_and_a_real_authenticated_session(self):
        code = await self.make_code()
        response = await self.redeem(self.secret(code), device_label="Tableta QA")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("set-cookie", response.headers)
        session = response.json()
        self.assertEqual(set(session), {
            "user_id", "session_id", "email", "role", "access_token", "refresh_token",
            "profile_role", "email_verified", "confirmation_status",
        })
        self.assertEqual(session["profile_role"], "elder")
        self.assertFalse(session["email_verified"])
        self.assertTrue(session["email"].endswith("@assisted.agecare.invalid"))
        self.assertNotIn("Marca de prueba clínica", response.text)
        user_id = UUID(session["user_id"])
        async with self.sessions() as db:
            user = await db.get(User, user_id)
            self.assertEqual(user.account_kind, "assisted")
            self.assertEqual(user.full_name, self.patient.full_name)
            self.assertNotEqual(user.password_hash, self.password_hash)
            self.assertTrue(user.password_hash.startswith("$argon2"))
            self.assertFalse(verify_password(self.password, user.password_hash))
            joined = await db.scalar(select(PatientMember).where(
                PatientMember.user_id == user_id, PatientMember.patient_id == self.patient.id,
            ))
            self.assertEqual(joined.role, RoleType.ELDER)
            self.assertFalse(joined.is_owner)
        self.assertEqual((await self.me(session)).json()["user_id"], session["user_id"])
        fresh = await self.refresh(session)
        self.assertEqual(fresh.status_code, 200)
        self.assertEqual(fresh.json()["session_id"], session["session_id"])
        self.assertEqual((await self.current()).json()["status"], "redeemed")

    async def test_numeric_code_consumes_qr_and_preserves_leading_zeros(self):
        with patch.object(elder_pairing.secrets, "randbelow", return_value=23):
            code = await self.make_code()
        self.assertEqual(code["short_code"], "000000000023")
        result = await self.redeem(code["short_code"])
        self.assertEqual(result.status_code, 200)
        self.assert_invalid(await self.redeem(self.secret(code)))

    async def test_numeric_collision_retries_and_does_not_reuse_previous_pairing(self):
        with patch.object(elder_pairing.secrets, "randbelow", side_effect=[23, 23, 42]):
            first = await self.make_code()
            second = await self.make_code()
        self.assertNotEqual(first["short_code"], second["short_code"])
        self.assert_invalid(await self.redeem(first["short_code"]))
        self.assertEqual((await self.redeem(second["short_code"])).status_code, 200)

    async def test_reconnect_revokes_the_previous_session_family(self):
        first_code = await self.make_code()
        first = (await self.redeem(first_code["short_code"])).json()
        rotated = (await self.refresh(first)).json()
        self.assertEqual((await self.me(rotated)).status_code, 200)
        async with self.sessions() as db:
            subscription = PushSubscription(
                user_id=UUID(first["user_id"]), family_id=UUID(first["session_id"]),
                endpoint_hash="a" * 64, endpoint="https://example.invalid/push",
                p256dh="fixture", auth="fixture",
            )
            db.add(subscription)
            await db.commit()
            subscription_id = subscription.id
        second_code = await self.make_code()
        second_response = await self.redeem(self.secret(second_code))
        self.assertEqual(second_response.status_code, 200)
        second = second_response.json()
        self.assertEqual(first["user_id"], second["user_id"])
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertEqual((await self.me(second)).status_code, 200)
        self.assert_error(await self.me(rotated), 401, "SESSION_SUPERSEDED")
        self.assert_error(await self.refresh(rotated), 401, "SESSION_SUPERSEDED")
        async with self.sessions() as db:
            count = await db.scalar(select(func.count()).select_from(PatientMember).where(
                PatientMember.patient_id == self.patient.id, PatientMember.role == RoleType.ELDER,
            ))
            self.assertEqual(count, 1)
            self.assertIsNone(await db.get(PushSubscription, subscription_id))

    async def test_failed_session_issue_does_not_consume_pairing_or_leave_user(self):
        code = await self.make_code()
        with patch.object(elder_pairing, "issue", side_effect=AppError(503, "TEST_FAILURE", "Indisponible.")):
            self.assert_error(await self.redeem(self.secret(code)), 503, "TEST_FAILURE")
        self.assertEqual((await self.current()).json()["status"], "pending")
        async with self.sessions() as db:
            assisted = await db.scalar(select(User.id).where(User.account_kind == "assisted"))
            self.assertIsNone(assisted)
        self.assertEqual((await self.redeem(self.secret(code))).status_code, 200)

    async def test_standard_elder_conflict_does_not_consume_the_pairing(self):
        async with self.sessions() as db:
            standard = self.user("elder-standard", RoleType.ELDER)
            db.add(standard)
            await db.flush()
            db.add(PatientMember(patient_id=self.patient.id, user_id=standard.id, role=RoleType.ELDER, is_owner=False))
            await db.commit()
        code = await self.make_code()
        self.assert_error(await self.redeem(code["short_code"]), 409, "ELDER_ALREADY_LINKED")
        self.assertEqual((await self.current()).json()["status"], "pending")
        async with self.sessions() as db:
            pairing = await db.get(ElderPairing, UUID(code["pairing_id"]))
            self.assertIsNone(pairing.redeemed_at)
            self.assertIsNone(pairing.redeemed_by)

    async def test_assisted_login_confirmation_recovery_and_email_invitation_are_blocked(self):
        code = await self.make_code()
        session = (await self.redeem(code["short_code"])).json()
        # Even a known valid Argon2 hash cannot enable password login on this kind of account.
        async with self.sessions() as db:
            await db.execute(update(User).where(User.id == UUID(session["user_id"]))
                .values(password_hash=self.password_hash))
            await db.commit()
        login = "/api/v1/auth/login"
        denied = await self.client.post(login, json={"email": session["email"], "password": self.password})
        unknown = await self.client.post(login, json={"email": "unknown@example.com", "password": self.password})
        self.assertEqual(self.assert_error(denied, 401, "INVALID_CREDENTIALS"),
                         self.assert_error(unknown, 401, "INVALID_CREDENTIALS"))

        headers = {"Authorization": "Bearer " + session["access_token"]}
        with patch("app.features.email_confirmation.send_confirmation_message", new_callable=AsyncMock) as confirmation:
            self.assert_error(await self.client.post("/api/v1/auth/confirmation-email", headers=headers),
                              403, "ASSISTED_EMAIL_UNAVAILABLE")
            self.assert_error(await self.client.post("/api/v1/auth/verify-email-code", headers=headers,
                                                     json={"token": "123456789012"}),
                              403, "ASSISTED_EMAIL_UNAVAILABLE")
            for path in ("/forgot-password", "/reset-password"):
                self.assert_error(await self.client.post("/api/v1/auth" + path,
                                                         json={"email": session["email"]}),
                                  404, "NOT_FOUND")
            confirmation.assert_not_awaited()
        with patch("app.features.circle_router.send_invitation", new_callable=AsyncMock) as send:
            invitation = await self.client.post(f"/api/v1/patients/{self.patient.id}/invitations",
                headers=self.headers(self.owner), json={"email": session["email"], "role": "elder"})
            self.assert_error(invitation, 422, "VALIDATION_ERROR")
            send.assert_not_awaited()
        self.assert_error(await self.client.get("/api/v1/invitations/pending", headers=headers),
                          403, "EMAIL_NOT_VERIFIED")

    async def test_removal_revokes_access_refresh_and_outstanding_pairing(self):
        first = await self.make_code()
        session = (await self.redeem(first["short_code"])).json()
        issued = await self.client.post("/api/v1/reminder-sync/credential",
            headers={"Authorization": "Bearer " + session["access_token"]})
        self.assertEqual(issued.status_code, 200)
        outstanding = await self.make_code()
        route = f"/api/v1/patients/{self.patient.id}/members/elder"
        self.assert_error(await self.client.delete(route, headers=self.headers(self.relative)), 404, "NOT_FOUND")
        self.assertEqual((await self.me(session)).status_code, 200)
        self.assertEqual((await self.client.delete(route, headers=self.headers(self.owner))).status_code, 204)
        self.assert_error(await self.me(session), 401, "UNAUTHORIZED")
        self.assert_error(await self.refresh(session), 401, "UNAUTHORIZED")
        self.assert_error(await self.client.post("/api/v1/reminder-sync/calendar",
            headers={"Authorization": "Bearer " + issued.json()["token"]},
            json={"circles": [{"id": str(self.patient.id)}]}), 401, "REMINDER_SYNC_REJECTED")
        self.assert_invalid(await self.redeem(self.secret(outstanding)))
        async with self.sessions() as db:
            self.assertIsNone(await db.scalar(select(PatientMember.id).where(
                PatientMember.user_id == UUID(session["user_id"]),
                PatientMember.patient_id == self.patient.id,
            )))
            revoked = await db.scalar(select(RefreshSession.revoked_at)
                .where(RefreshSession.user_id == UUID(session["user_id"])))
            self.assertIsNotNone(revoked)

    async def test_creation_limit_applies_by_owner_across_patients(self):
        async with self.sessions() as db:
            second = await self.add_patient(db, self.owner)
            await db.commit()
        for _ in range(5):
            await self.make_code()
        self.assert_error(await self.create(patient=second), 429, "RATE_LIMITED")
        self.assertEqual((await self.create(user=self.outsider, patient=self.foreign_patient)).status_code, 201)

    async def test_creation_limit_by_patient_persists_after_owner_changes(self):
        for _ in range(5):
            await self.make_code()
        async with self.sessions() as db:
            await db.execute(update(PatientMember).where(
                PatientMember.patient_id == self.patient.id, PatientMember.user_id == self.owner.id,
            ).values(is_owner=False))
            await db.execute(update(PatientMember).where(
                PatientMember.patient_id == self.patient.id, PatientMember.user_id == self.relative.id,
            ).values(is_owner=True))
            await db.commit()
        self.assert_error(await self.create(user=self.relative), 429, "RATE_LIMITED")
        async with self.sessions() as db:
            cutoff = datetime.now(timezone.utc) - timedelta(hours=1, seconds=5)
            await db.execute(update(ElderPairing).where(ElderPairing.patient_id == self.patient.id)
                             .values(created_at=cutoff))
            await db.commit()
        self.assertEqual((await self.create(user=self.relative)).status_code, 201)

    async def test_five_failures_block_invalid_codes_but_allow_valid_codes(self):
        code = await self.make_code()
        clock = [1000.0]
        with patch.object(elder_pairing, "monotonic", side_effect=lambda: clock[0]):
            for _ in range(5):
                self.assert_invalid(await self.redeem("z" * 43))
            self.assert_error(await self.redeem("z" * 43), 429, "RATE_LIMITED")
            self.assert_error(await self.redeem("malformado"), 429, "RATE_LIMITED")
            self.assertEqual((await self.redeem(code["short_code"])).status_code, 200)
            self.assert_error(await self.redeem(self.secret(code)), 429, "RATE_LIMITED")
            async with self.http("192.0.2.11") as other_ip:
                self.assert_invalid(await self.redeem("z" * 43, client=other_ip))
            clock[0] += 301
            self.assert_invalid(await self.redeem(self.secret(code)))

    async def test_trusted_proxy_separates_clients_at_same_peer(self):
        code = await self.make_code()
        settings = get_settings().model_copy(update={"elder_pairing_trust_forwarded_for": True})
        first = {"X-Forwarded-For": "not-an-ip, ::ffff:198.51.100.20, 192.0.2.10"}
        first_ipv4 = {"X-Forwarded-For": "198.51.100.20, 192.0.2.10"}
        second = {"X-Forwarded-For": "198.51.100.21, 192.0.2.10"}
        third = {"X-Forwarded-For": "2001:db8::3, 192.0.2.10"}
        with patch.object(elder_pairing, "get_settings", return_value=settings), \
                patch.object(elder_pairing, "monotonic", return_value=1000.0):
            for _ in range(5):
                self.assert_invalid(await self.redeem("z" * 43, headers=first))
            for _ in range(5):
                self.assert_error(await self.redeem("z" * 43, headers=first_ipv4), 429, "RATE_LIMITED")
            self.assert_error(await self.redeem(self.secret(code), headers=first), 429, "RATE_LIMITED")
            self.assertEqual((await self.redeem(self.secret(code), headers=second)).status_code, 200)
            self.assert_invalid(await self.redeem("z" * 43, headers=third))

    async def test_forwarded_header_is_ignored_when_trust_is_disabled(self):
        code = await self.make_code()
        settings = get_settings().model_copy(update={"elder_pairing_trust_forwarded_for": False})
        with patch.object(elder_pairing, "get_settings", return_value=settings):
            for suffix in range(20, 25):
                self.assert_invalid(await self.redeem(
                    "z" * 43, headers={"X-Forwarded-For": f"198.51.100.{suffix}"},
                ))
            distinct = {"X-Forwarded-For": "198.51.100.30"}
            self.assert_error(await self.redeem("z" * 43, headers=distinct), 429, "RATE_LIMITED")
            self.assertEqual((await self.redeem(self.secret(code), headers=distinct)).status_code, 200)

    async def test_trusted_proxy_falls_back_to_peer_when_no_hop_is_valid(self):
        settings = get_settings().model_copy(update={"elder_pairing_trust_forwarded_for": True})
        with patch.object(elder_pairing, "get_settings", return_value=settings):
            for _ in range(5):
                self.assert_invalid(await self.redeem("z" * 43))
            invalid = {"X-Forwarded-For": "unknown, 198.51.100.80:443, invalid"}
            self.assert_error(await self.redeem("z" * 43, headers=invalid), 429, "RATE_LIMITED")

    async def test_tenth_request_consumes_the_last_slot_in_ip_window(self):
        clock = [1000.0]
        with patch.object(elder_pairing, "monotonic", side_effect=lambda: clock[0]):
            for _ in range(2):
                code = await self.make_code()
                for _ in range(4):
                    self.assert_invalid(await self.redeem("z" * 43))
                self.assertEqual((await self.redeem(self.secret(code))).status_code, 200)
            third = await self.make_code()
            self.assert_error(await self.redeem(self.secret(third)), 429, "RATE_LIMITED")
            clock[0] += 61
            self.assertEqual((await self.redeem(self.secret(third))).status_code, 200)


class ElderPairingMigrationTests(unittest.TestCase):
    def test_downgrade_sql_locks_and_checks_both_tables_before_dropping(self):
        root = Path(__file__).resolve().parents[1]
        output = StringIO()
        # Config without an INI leaves the suite's logging configuration intact.
        config = Config(output_buffer=output)
        config.set_main_option("script_location", str(root / "alembic"))
        settings = get_settings().model_copy(update={
            "database_url": "postgresql+asyncpg://qa:qa@127.0.0.1:1/offline_schema",
            "database_ssl": False,
        })
        with patch("app.core.config.get_settings", return_value=settings):
            command.downgrade(config, "elder_pairing_20261122:spike_20261121", sql=True)
        sql = " ".join(output.getvalue().split())
        lock = "LOCK TABLE users, elder_pairings IN ACCESS EXCLUSIVE MODE"
        guard = (
            "IF EXISTS (SELECT 1 FROM users WHERE account_kind = 'assisted') "
            "OR EXISTS (SELECT 1 FROM elder_pairings) THEN "
            "RAISE EXCEPTION 'No se puede revertir la vinculación QR:"
        )
        self.assertIn(lock, sql)
        self.assertIn(guard, sql)
        self.assertLess(sql.index("BEGIN;"), sql.index(lock))
        self.assertLess(sql.index(lock), sql.index(guard))
        self.assertLess(sql.index(guard), sql.index("DROP TABLE elder_pairings"))
        self.assertLess(sql.index(guard), sql.index("ALTER TABLE users DROP COLUMN account_kind"))
        self.assertLess(sql.index("ALTER TABLE users DROP COLUMN account_kind"), sql.index("COMMIT;"))
