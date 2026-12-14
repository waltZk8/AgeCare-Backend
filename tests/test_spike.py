"""Pruebas HTTP con datos ficticios. Spike siempre se reemplaza por MockTransport."""

import asyncio
import hmac
import json
import logging
import os
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import httpx
import jwt
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import JSON, event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token
from app.features import spike_integration
from app.core.exceptions import AppError
from app.features.spike_client import AUTH_PATH, TIMESERIES_PATH, USERINFO_PATH, WEBHOOK_MAX_BYTES, SpikeClient
from app.main import app
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.spike import HealthConsent, ProviderEvent, WearableConnection
from app.models.user import User
from app.models.vital import VitalReading

WEBHOOK = "/api/v1/integrations/spike/webhook"
POSTGRES_DSN = os.getenv("SPIKE_TEST_POSTGRES_DSN")
NOW = timezone.utc
CLIENT = httpx.AsyncClient
FIXTURE = {
    "_env_file": None,
    "database_url": "postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture",
    "jwt_secret": "test-only-jwt-secret-for-spike-suite",
    "spike_enabled": True,
    "spike_app_id": 9000,
    "spike_api_key": "fixture-hmac-secret-not-real",
    "spike_webhook_secret": "fixture-webhook-secret-not-real-at-least-32",
    "spike_api_base_url": "https://spike.example.test/v3",
    "consent_policy_version": "fixture-policy-v1",
}


def configuration(**overrides):
    return Settings(**(FIXTURE | overrides))


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"spike_app_id": ""}, "SPIKE_APP_ID"),
        ({"spike_api_key": "fixture-short"}, "SPIKE_API_KEY"),
        ({"spike_api_base_url": "http://example.test/v3"}, "SPIKE_API_BASE_URL"),
        ({"spike_api_base_url": "https://user:placeholder@example.test"}, "SPIKE_API_BASE_URL"),
        ({"spike_api_base_url": ""}, "SPIKE_API_BASE_URL"),
        ({"db_echo": True}, "DB_ECHO"),
    ],
)
def test_spike_rejects_invalid_configuration(changes, field):
    with pytest.raises(ValidationError, match=field) as caught:
        configuration(**changes)
    assert "fixture-short" not in str(caught.value)
    assert "placeholder" not in str(caught.value)
    assert FIXTURE["jwt_secret"] not in str(caught.value)
    assert FIXTURE["spike_api_key"] not in str(caught.value)


def test_empty_template_leaves_wearables_disabled(monkeypatch):
    for key in FIXTURE:
        if key.startswith(("spike", "consent")):
            monkeypatch.setenv(key.upper(), "")
    monkeypatch.setenv("WEARABLE_SIMULATOR_ENABLED", "")
    settings = Settings(_env_file=None, database_url=FIXTURE["database_url"], jwt_secret=FIXTURE["jwt_secret"])
    assert not settings.spike_enabled
    assert not settings.wearable_simulator_enabled
    assert settings.spike_app_id is None
    assert settings.consent_policy_version == ""
    assert isinstance(configuration().spike_api_key, SecretStr)


@pytest.mark.parametrize(
    ("metric", "unit", "value", "agecare_unit", "accepted"),
    [
        ("spo2", "percentage", 98, "%", True),
        ("spo2", "percentage", 101, "%", False),
        ("spo2", "count", 98, "%", False),
        ("steps", "count", 25, "pasos", True),
        ("steps", "count", 25.5, "pasos", False),
    ],
)
def test_spike_series_validates_units_and_ranges(metric, unit, value, agecare_unit, accepted):
    at = datetime.now(NOW)
    data = {
        "metric": metric, "from_timestamp": at.isoformat(),
        "unit": unit, "offsets": [0], "durations": [0], "values": [value],
    }
    args = (data, metric, "garmin", at, at + timedelta(milliseconds=1))
    if accepted:
        samples = SpikeClient._normalize_series(*args)
        assert len(samples) == 1
        assert samples[0].unit == agecare_unit
    else:
        with pytest.raises(AppError):
            SpikeClient._normalize_series(*args)


def test_spike_accepts_empty_series_but_rejects_missing_alignment():
    at = datetime.now(NOW)
    data = {"metric": "heartrate", "offsets": None, "durations": None, "values": None}
    assert SpikeClient._normalize_series(data, "heartrate", "garmin", at, at) == []
    with pytest.raises(AppError):
        SpikeClient._normalize_series(data | {"values": [80]}, "heartrate", "garmin", at, at)


def test_spike_accepts_sparse_empty_timeseries_response():
    start = datetime(2026, 12, 12, tzinfo=NOW)
    end = start + timedelta(hours=1)
    response = {
        "metric": "heartrate", "from_timestamp": start.isoformat(), "to_timestamp": end.isoformat(),
    }
    assert SpikeClient._normalize_series(response, "heartrate", "garmin", start, end) == []


def test_spike_timeseries_sends_whole_seconds_in_utc():
    def mock(request):
        assert request.url.path.endswith(TIMESERIES_PATH)
        assert request.url.params["from_timestamp"] == "2026-12-12T13:00:00Z"
        assert request.url.params["to_timestamp"] == "2026-12-12T13:00:01Z"
        return httpx.Response(200, json={})

    start = datetime.fromisoformat("2026-12-12T10:00:00.123456-03:00")
    async def fetch():
        async with CLIENT(transport=httpx.MockTransport(mock)) as http:
            await SpikeClient(configuration(), http)._series(
                "fixture", "heartrate", "garmin", start, start + timedelta(milliseconds=1),
            )

    asyncio.run(fetch())


@pytest.mark.parametrize(("failure", "warning"), [
    ("http", "auth/hmac 503 HTTPStatusError"),
    ("transport", "userinfo ConnectError"),
    ("userinfo", "userinfo 200 ValidationError"),
    ("series", "queries/timeseries 200 ValidationError"),
])
def test_spike_warning_logs_only_route_status_and_error_type(failure, warning, caplog):
    user_id = "opaque-test-spike-user"
    token = "mock.test.bearer"
    body = "sensitive-response-marker"
    signature = None

    def mock(request):
        nonlocal signature
        if request.url.path.endswith(AUTH_PATH):
            signature = json.loads(request.content)["signature"]
            if failure == "http":
                return httpx.Response(503, text=body)
            return httpx.Response(200, json={"access_token": token})
        assert request.headers["Authorization"] == f"Bearer {token}"
        if request.url.path.endswith(USERINFO_PATH):
            if failure == "transport":
                raise httpx.ConnectError(body, request=request)
            if failure == "userinfo":
                return httpx.Response(200, json={"integrated_providers": body})
            return httpx.Response(200, json={"integrated_providers": [
                {"provider_slug": "garmin", "is_integration_broken": False},
            ]})
        assert request.url.path.endswith(TIMESERIES_PATH)
        return httpx.Response(200, json={"metric": "heartrate", "values": [body]})

    caplog.set_level(logging.INFO)
    start = datetime(2026, 12, 12, tzinfo=NOW)
    async def fetch():
        async with CLIENT(transport=httpx.MockTransport(mock)) as http:
            await SpikeClient(configuration(), http).pull_samples(user_id, None, start, start + timedelta(hours=1))

    with pytest.raises(AppError, match="Spike"):
        asyncio.run(fetch())

    records = [record for record in caplog.records if record.name == "app.features.spike_client"]
    assert [(record.levelname, record.getMessage(), record.exc_info) for record in records] == [
        ("WARNING", warning, None),
    ]
    assert signature
    for marker in (user_id, token, body, signature, "spike.example.test", "from_timestamp"):
        assert marker not in caplog.text


class SpikeTests(unittest.IsolatedAsyncioTestCase):
    @pytest.fixture(autouse=True)
    def capture(self, caplog):
        self.caplog = caplog

    async def asyncSetUp(self):
        _hits.clear()
        self.addCleanup(_hits.clear)
        self.settings = configuration()
        self.outbound = []
        self.sample_value = 83.12563
        self.sample_unit = "bpm"
        self.send_expiry = True
        self.token_subject = None
        self.webhook_event = None
        self.series_status = 200
        self.pull_providers = None
        self.pull_measured_at = None
        self.pull_oversize = None
        self.on_userinfo = None
        self.sleep_payload = {}
        self.sleep_status = 200
        if POSTGRES_DSN:
            url = make_url(POSTGRES_DSN)
            assert url.drivername == "postgresql+asyncpg" and url.host == "127.0.0.1"
            assert url.database and url.database.startswith("agecare_spike_")
            assert url.port and not url.query
            self.engine = create_async_engine(url, connect_args={"ssl": False})
            self.addAsyncCleanup(self.engine.dispose)
            async with self.engine.connect() as db:
                version = int(await db.scalar(text("SHOW server_version_num")))
                assert 160000 <= version < 170000
                assert await db.scalar(text("SELECT version_num FROM alembic_version")) == "spike_20261121"
        else:
            self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
            self.addAsyncCleanup(self.engine.dispose)

            @event.listens_for(self.engine.sync_engine, "connect")
            def enable_foreign_keys(connection, _):
                connection.execute("PRAGMA foreign_keys=ON")

            original = {key: Patient.__table__.c[key].type for key in ("conditions", "extra")}
            self.addCleanup(self.restore_types, original)
            for key in original:
                Patient.__table__.c[key].type = JSON()
            async with self.engine.begin() as db:
                await db.run_sync(Base.metadata.create_all)

        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)

        async def database():
            async with self.sessions() as db:
                yield db

        overrides = dict(app.dependency_overrides)
        self.addCleanup(self.restore_overrides, overrides)
        app.dependency_overrides[get_db] = database
        self.enterContext(patch.object(spike_integration, "get_settings", side_effect=lambda: self.settings))
        self.enterContext(patch.object(spike_integration.httpx, "AsyncClient", side_effect=self.spike_http))
        self.client = CLIENT(transport=httpx.ASGITransport(app=app), base_url="http://agecare.test")
        self.addAsyncCleanup(self.client.aclose)

        async with self.sessions() as db:
            self.users = {}
            for name, role in (("owner", RoleType.FAMILY), ("family", RoleType.FAMILY), ("doctor", RoleType.DOCTOR), ("elder", RoleType.ELDER)):
                user = User(
                    id=uuid4(), full_name="Cuenta ficticia",
                    email=f"{uuid4().hex}@example.test", password_hash="fixture-only",
                    email_verified=True, profile_role=role,
                )
                self.users[name] = user
                db.add(user)
            self.patient = Patient(id=uuid4(), full_name="Persona ficticia", birth_date=date(1950, 1, 1))
            self.other_patient = Patient(id=uuid4(), full_name="Otra persona ficticia", birth_date=date(1951, 1, 1))
            db.add_all([self.patient, self.other_patient])
            await db.flush()
            for name, user in self.users.items():
                db.add(PatientMember(
                    patient_id=self.patient.id, user_id=user.id, role=user.profile_role,
                    is_owner=name in ("owner", "doctor"),
                ))
            db.add(PatientMember(
                patient_id=self.other_patient.id, user_id=self.users["family"].id,
                role=RoleType.FAMILY, is_owner=True,
            ))
            await db.commit()
        self.path = f"/api/v1/patients/{self.patient.id}/wearable"

    def restore_types(self, original):
        for key, value in original.items():
            Patient.__table__.c[key].type = value

    def restore_overrides(self, overrides):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)

    def spike_http(self, **kwargs):
        return CLIENT(transport=httpx.MockTransport(self.mock_spike), **kwargs)

    async def mock_spike(self, request):
        self.outbound.append(request)
        assert request.url.host == "spike.example.test"
        if request.url.path.endswith("/" + AUTH_PATH):
            payload = json.loads(request.content)
            subject = payload["application_user_id"]
            expected = hmac.digest(FIXTURE["spike_api_key"].encode(), subject.encode(), "sha256").hex()
            assert payload == {"application_id": 9000, "application_user_id": subject, "signature": expected}
            claims = {"sub": self.token_subject or subject}
            if self.send_expiry:
                claims["exp"] = int(datetime.now(NOW).timestamp()) + 120
            return httpx.Response(200, json={"access_token": jwt.encode(claims, FIXTURE["jwt_secret"])})
        assert request.headers["Authorization"].startswith("Bearer ")
        if request.url.path.endswith("/" + USERINFO_PATH):
            assert request.method == "GET"
            if self.on_userinfo is not None:
                await self.on_userinfo()
            return httpx.Response(200, json={"integrated_providers": self.pull_providers})
        if request.url.path.endswith("/queries/sleeps"):
            assert request.url.params["providers"] == "garmin"
            assert request.url.params["include_stages"] == "true"
            assert date.fromisoformat(request.url.params["from_date"]) <= date.fromisoformat(request.url.params["to_date"])
            return httpx.Response(self.sleep_status, json=self.sleep_payload)
        assert request.url.path.endswith("/" + TIMESERIES_PATH)
        if self.pull_measured_at is not None:
            assert request.method == "GET"
            return self.pull_series(request)
        assert request.url.params["providers"] == "garmin"
        assert request.url.params["metric"] == "heartrate"
        return httpx.Response(self.series_status, json={
            "metric": "heartrate", "start_at": self.webhook_event["earliest_record_start_at"],
            "offsets": [0], "durations": [0], "values": [self.sample_value],
            "providers": ["garmin"], "unit": self.sample_unit,
        })

    def pull_series(self, request):
        params = request.url.params
        start = datetime.fromisoformat(params["from_timestamp"])
        stop = datetime.fromisoformat(params["to_timestamp"])
        assert params["providers"] == "garmin"
        metric = params["metric"]
        assert metric in ("heartrate", "steps", "spo2")
        if self.series_status != 200 and metric == "steps":
            return httpx.Response(self.series_status)
        if self.pull_oversize == "bytes" and stop - start > timedelta(hours=1):
            return httpx.Response(200, content=b" " * (512 * 1024 + 1))
        if self.pull_oversize == "count" and stop - start > timedelta(hours=1):
            return httpx.Response(200, json={
                "metric": metric, "from_timestamp": start.isoformat(),
                "offsets": [0] * 4097, "durations": [0] * 4097, "values": [80] * 4097,
            })
        # Utiliza una fecha base estable al repetir ventanas con distintos límites.
        base = self.pull_measured_at
        first = int((start - base).total_seconds() * 1000) - 1
        last = int((stop - base).total_seconds() * 1000) + 1
        offsets = [first, last, 10**18]
        if start <= base < stop:
            offsets.insert(1, 0)
        return httpx.Response(200, json={
            "metric": metric, ("from_timestamp" if metric == "steps" else "start_at"): base.isoformat(),
            "offsets": offsets, "durations": [0] * len(offsets),
            "values": [{"heartrate": self.sample_value, "steps": 360, "spo2": 97}[metric]] * len(offsets),
            "providers": ["garmin"], "unit": {"heartrate": "bpm", "steps": "count", "spo2": "percentage"}[metric],
        })

    def headers(self, user="elder"):
        return {"Authorization": "Bearer " + create_access_token(self.users[user].id)}

    def payload(self, provider_user_id, event_type="record_change", **overrides):
        now = datetime.now(NOW)
        return {
            "event_id": uuid4().hex, "application_user_id": provider_user_id,
            "timestamp": now.isoformat(), "event_type": event_type, "provider_slug": "garmin",
            "metrics": ["heartrate"], "earliest_record_start_at": now.isoformat(),
            "latest_record_end_at": now.isoformat(),
        } | overrides

    def signature(self, raw):
        return hmac.digest(FIXTURE["spike_webhook_secret"].encode(), raw, "sha256").hex()

    async def webhook(self, payload, **kwargs):
        self.webhook_event = payload
        raw = json.dumps([payload], **kwargs).encode()
        return await self.client.post(WEBHOOK, content=raw, headers={"X-Body-Signature": self.signature(raw)})

    async def begin(self, *, activate=True):
        consent = await self.client.post(self.path + "/consent", headers=self.headers())
        self.assertEqual(consent.status_code, 200, consent.text)
        linked = await self.client.post(self.path, headers=self.headers())
        self.assertEqual(linked.json(), {"status": "pending"})
        async with self.sessions() as db:
            row = await db.scalar(select(WearableConnection).where(WearableConnection.patient_id == self.patient.id))
        if activate:
            response = await self.webhook(self.payload(row.provider_user_id, "provider_integration_created"))
            self.assertEqual(response.status_code, 200, response.text)
        return row

    async def counts(self):
        async with self.sessions() as db:
            events = await db.scalar(select(func.count()).select_from(ProviderEvent))
            readings = await db.scalar(
                select(func.count()).select_from(VitalReading).where(VitalReading.patient_id == self.patient.id)
            )
            return events, readings

    async def test_empty_policy_blocks_grant(self):
        self.settings = configuration(consent_policy_version="")
        response = await self.client.post(self.path + "/consent", headers=self.headers())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "CONSENT_POLICY_NOT_CONFIGURED")

    async def test_consent_required_and_repeated_grant_and_link(self):
        response = await self.client.post(self.path, headers=self.headers())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "CONSENT_REQUIRED")
        await self.begin(activate=False)
        self.assertEqual((await self.client.post(self.path + "/consent", headers=self.headers())).status_code, 200)
        self.assertEqual((await self.client.post(self.path, headers=self.headers())).json(), {"status": "pending"})
        async with self.sessions() as db:
            for model in (HealthConsent, WearableConnection):
                count = await db.scalar(select(func.count()).select_from(model).where(model.patient_id == self.patient.id))
                self.assertEqual(count, 1)

    async def test_disabled_routes_do_not_open_db_or_require_auth(self):
        self.settings = configuration(spike_enabled=False)

        async def unexpected_db():
            self.fail("La ruta Spike deshabilitada abrió una sesión")

        app.dependency_overrides[get_db] = unexpected_db
        for method, path in [
            ("POST", self.path), ("POST", self.path + "/consent"),
            ("DELETE", self.path + "/consent"), ("GET", self.path + "/status"),
            ("POST", self.path + "/spike-session"), ("POST", self.path + "/spike-connection"), ("POST", WEBHOOK),
        ]:
            response = await self.client.request(method, path)
            self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(response.json()["error"]["code"], "PROVIDER_DISABLED")

    async def test_membership_and_role_against_idor(self):
        other = self.path.replace(str(self.patient.id), str(self.other_patient.id))
        for method, suffix in [
            ("POST", ""), ("POST", "/consent"), ("DELETE", "/consent"),
            ("GET", "/status"), ("POST", "/spike-session"), ("POST", "/spike-connection"),
        ]:
            for path, user in ((other, "elder"), (self.path, "owner"), (self.path, "family"), (self.path, "doctor")):
                response = await self.client.request(method, path + suffix, headers=self.headers(user))
                self.assertEqual(response.status_code, 403, response.text)
            response = await self.client.request(method, self.path + suffix)
            self.assertEqual(response.status_code, 401, response.text)
        self.assertEqual(self.outbound, [])

    async def test_removing_the_elder_closes_consent_and_stops_readings(self):
        row = await self.begin()
        route = f"/api/v1/patients/{self.patient.id}/members/elder"
        removed = await self.client.delete(route, headers=self.headers("owner"))
        self.assertEqual(removed.status_code, 204, removed.text)
        async with self.sessions() as db:
            consent = await db.get(HealthConsent, row.consent_id)
            connection = await db.get(WearableConnection, row.id)
            self.assertIsNotNone(consent.revoked_at)
            self.assertEqual(connection.status, "revoked")
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id))).status_code, 200)
        self.assertEqual((await self.counts())[1], 0)

    async def prepare_pull(self):
        self.settings = configuration(spike_webhook_secret="")
        row = await self.begin(activate=False)
        self.pull_providers = [
            {"provider_slug": "fitbit", "is_integration_broken": True},
            {"provider_slug": "garmin", "is_integration_broken": False},
        ]
        async with self.sessions() as db:
            connection = await db.get(WearableConnection, row.id)
            connection.linked_at -= timedelta(minutes=2)
            consent = await db.get(HealthConsent, connection.consent_id)
            consent.granted_at -= timedelta(minutes=2)
            self.pull_measured_at = spike_integration.as_utc(connection.linked_at) + timedelta(seconds=30)
            await db.commit()
        return row

    async def sync(self, user="elder"):
        return await self.client.post(self.path + "/sync", headers=self.headers(user))

    async def test_pull_activates_and_deduplicates_both_metrics_without_webhook(self):
        row = await self.prepare_pull()
        response = await self.sync()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"status": "active", "inserted": 2})
        self.assertEqual((await self.sync()).json(), {"status": "active", "inserted": 0})
        async with self.sessions() as db:
            connection = await db.get(WearableConnection, row.id)
            self.assertEqual(connection.provider_slug, "garmin")
            self.assertIsNotNone(connection.last_sync_at)
            readings = (await db.scalars(select(VitalReading).where(
                VitalReading.patient_id == self.patient.id,
            ))).all()
            self.assertEqual({(item.type, item.unit, item.source) for item in readings},
                             {("heart_rate", "bpm", "wearable"), ("steps", "pasos", "wearable")})
        self.assertEqual(await self.counts(), (0, 2))
        self.assertFalse(any(req.url.params.get("metric") == "spo2" or req.url.path.endswith("/sleeps")
                             for req in self.outbound))

    async def authorize_extended(self, role="elder"):
        status = await self.client.get(self.path + "/status", headers=self.headers("elder"))
        version = status.json().get("extended_policy_version")
        return await self.client.post(self.path + "/extended-consent", headers=self.headers(role),
                                      json={"policy_version": version})

    async def test_extended_consent_uses_existing_link_and_sleep_correction_preserves_id(self):
        row = await self.prepare_pull()
        self.assertEqual((await self.authorize_extended("doctor")).status_code, 403)
        self.assertEqual((await self.authorize_extended()).status_code, 200)
        credentials = await self.client.post(self.path + "/spike-connection", headers=self.headers())
        self.assertTrue(credentials.json()["includes_sleep_oxygen"])
        self.assertEqual(credentials.json()["end_user_id"], row.provider_user_id)
        start = self.pull_measured_at - timedelta(hours=8)
        sleep = {
            "start_at_timestamp": start.isoformat(), "end_at_timestamp": self.pull_measured_at.isoformat(),
            "modified_at": self.pull_measured_at.isoformat(), "duration": 28_800_000,
            "provider_slug": "garmin", "record_ids": ["record-1"],
            "metrics": {"sleep_duration": 27_000_000, "sleep_duration_deep": 5_400_000},
        }
        self.sleep_payload = {"sleeps": [sleep]}
        self.assertEqual((await self.sync()).json()["inserted"], 4)
        latest_url = self.path.replace("/wearable", "/vitals/latest")
        latest = (await self.client.get(latest_url, headers=self.headers())).json()["items"]
        by_type = {item["type"]: item for item in latest}
        self.assertEqual(by_type["spo2"]["value"], 97)
        original = by_type["sleep_duration"]
        self.assertEqual(original["value"], 450)
        self.assertEqual(original["sleep_stages"], {"deep": 90})
        # En etapa 2 solo se guardaban las fases y la fecha de revisión.
        async with self.sessions() as db:
            row = await db.scalar(select(VitalReading).where(
                VitalReading.patient_id == self.patient.id, VitalReading.type == "sleep_duration",
            ))
            row.meta = {key: value for key, value in row.meta.items() if key in {
                "sleep_stages", "sleep_modified_at",
            }}
            await db.commit()
        sleep["record_ids"] = ["record-1", "extra-stage"]
        sleep["end_at_timestamp"] = (self.pull_measured_at + timedelta(seconds=5)).isoformat()
        sleep["modified_at"] = sleep["end_at_timestamp"]
        sleep["metrics"] = {"sleep_duration": 28_800_000, "sleep_duration_rem": 3_600_000}
        sleep["stages"] = [{"stage": "awake", "duration": 600_000}]
        self.assertEqual((await self.sync()).json()["inserted"], 0)
        history = (await self.client.get(latest_url.removesuffix("/latest"), headers=self.headers())).json()["items"]
        sleeps = [item for item in history if item["type"].startswith("sleep")]
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(sleeps[0]["reading_id"], original["reading_id"])
        self.assertEqual(sleeps[0]["value"], 480)
        self.assertEqual(sleeps[0]["sleep_stages"], {"rem": 60, "awake": 10})
        summary = (await self.client.get(latest_url.replace("/latest", "/summary"), headers=self.headers())).json()
        self.assertEqual(len(summary["summary"]["sleep"]["days"]), 7)
        self.assertEqual(summary["summary"]["sleep"]["days"][-1]["total"], 480)
        from app.features.assistant_context import referenced_item, vital_readings
        async with self.sessions() as db:
            today = self.pull_measured_at.date()
            signs = await vital_readings(db, self.patient.id, today - timedelta(days=1), today + timedelta(days=1))
            self.assertTrue(any(sign.type == "spo2" for sign in signs))
            self.assertFalse(any(sign.type.startswith("sleep") for sign in signs))
            from uuid import UUID
            self.assertIsNone(await referenced_item(db, self.patient.id, {}, "vital", UUID(original["reading_id"])))
            entry, reference = await referenced_item(
                db, self.patient.id, {"circle.read"}, "vital", UUID(original["reading_id"]),
            )
            self.assertEqual(entry["value"], 480)
            self.assertEqual(reference["label"], "Sueño")

    async def test_sleep_failure_and_nullable_sleeps_do_not_block_legacy_metrics(self):
        await self.prepare_pull()
        self.assertEqual((await self.authorize_extended()).status_code, 200)
        self.sleep_status = 503
        self.assertEqual((await self.sync()).json()["inserted"], 3)
        self.sleep_status = 200
        for payload in ({}, {"sleeps": None}):
            self.sleep_payload = payload
            self.assertEqual((await self.sync()).json()["inserted"], 0)

    async def test_pull_no_provider_or_only_broken_leaves_link_pending(self):
        row = await self.prepare_pull()
        for providers in (None, [], self.pull_providers[:1]):
            self.pull_providers = providers
            self.assertEqual((await self.sync()).json(), {"status": "pending", "inserted": 0})
        self.assertEqual(len(self.outbound), 6)
        async with self.sessions() as db:
            connection = await db.get(WearableConnection, row.id)
            self.assertIsNone(connection.last_sync_at)
            self.assertIsNone(connection.provider_slug)
        self.assertEqual(await self.counts(), (0, 0))

    async def test_pull_rechecks_consent_revoked_during_userinfo(self):
        row = await self.prepare_pull()

        async def revoke():
            response = await self.client.delete(self.path + "/consent", headers=self.headers())
            self.assertEqual(response.status_code, 204, response.text)

        self.on_userinfo = revoke
        response = await self.sync()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("CONSENT_REQUIRED", response.text)
        self.assertEqual(await self.counts(), (0, 0))
        async with self.sessions() as db:
            connection = await db.get(WearableConnection, row.id)
            self.assertEqual(connection.status, "revoked")
            self.assertIsNone(connection.last_sync_at)

    async def test_pull_error_preserves_connection_and_does_not_keep_partial_series(self):
        row = await self.prepare_pull()
        self.series_status = 502
        response = await self.sync()
        self.assertEqual(response.status_code, 502, response.text)
        self.assertIn("PROVIDER_RESPONSE_INVALID", response.text)
        self.assertEqual(await self.counts(), (0, 0))
        async with self.sessions() as db:
            connection = await db.get(WearableConnection, row.id)
            self.assertEqual(connection.status, "pending")
            self.assertIsNone(connection.last_sync_at)

    async def test_pull_role_cross_circle_and_rate_limit(self):
        await self.prepare_pull()
        self.assertEqual((await self.sync("doctor")).status_code, 403)
        self.assertEqual((await self.sync("owner")).status_code, 403)
        foreign = await self.client.post(
            f"/api/v1/patients/{self.other_patient.id}/wearable/sync", headers=self.headers(),
        )
        self.assertEqual(foreign.status_code, 403)
        self.assertEqual((await self.sync()).status_code, 429)
        self.assertFalse(self.outbound)

    async def test_pull_caps_window_and_splits_series_by_bytes_and_values(self):
        row = await self.prepare_pull()
        now = datetime.now(NOW)
        async with self.sessions() as db:
            connection = await db.get(WearableConnection, row.id)
            connection.linked_at = now - timedelta(days=8)
            connection.last_sync_at = now - timedelta(days=5)
            consent = await db.get(HealthConsent, connection.consent_id)
            consent.granted_at = now - timedelta(days=9)
            await db.commit()
        self.pull_measured_at = now - timedelta(minutes=5)
        for limit in ("count", "bytes"):
            self.pull_oversize = limit
            self.outbound.clear()
            response = await self.sync()
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"status": "active", "inserted": 2 if limit == "count" else 0})
            params = [req.url.params for req in self.outbound if req.url.path.endswith(TIMESERIES_PATH)]
            first_start = datetime.fromisoformat(params[0]["from_timestamp"])
            expected_hours = 72 if limit == "count" else 24
            self.assertLess(abs(first_start - (now - timedelta(hours=expected_hours))), timedelta(seconds=3))
            windows = [datetime.fromisoformat(p["to_timestamp"]) - datetime.fromisoformat(p["from_timestamp"])
                       for p in params]
            self.assertGreater(max(windows), timedelta(hours=1))
            self.assertLessEqual(max(windows), timedelta(hours=24))
            self.assertLessEqual(min(windows), timedelta(hours=1))

    async def test_signature_invalid_or_absent_or_secret_unconfigured(self):
        raw = b"[]"

        async def unexpected_db():
            self.fail("El webhook rechazado abrió una sesión")

        app.dependency_overrides[get_db] = unexpected_db
        for supplied in ("", "0" * 64, "é" * 64, self.signature(b"[ ]")):
            headers = {"X-Body-Signature": supplied} if supplied and supplied.isascii() else {}
            response = await self.client.post(WEBHOOK, content=raw, headers=headers)
            self.assertEqual(response.status_code, 401, response.text)
        self.settings = configuration(spike_webhook_secret="")
        response = await self.client.post(WEBHOOK, content=raw, headers={"X-Body-Signature": self.signature(raw)})
        self.assertEqual(response.status_code, 401)

    async def test_oversized_stream_without_length(self):
        async def stream():
            yield b"a" * WEBHOOK_MAX_BYTES
            yield b"b"

        response = await self.client.post(
            WEBHOOK, content=stream(), headers={"X-Body-Signature": "0" * 64},
        )
        self.assertEqual(response.status_code, 413)

    async def test_signed_invalid_payload_rejected_without_database(self):
        async def unexpected_db():
            self.fail("El evento inválido abrió una sesión")

        app.dependency_overrides[get_db] = unexpected_db
        for raw in (
            b'{"invalid":true}', b"broken json",
            json.dumps([self.payload(str(uuid4()), timestamp=12345)]).encode(),
            json.dumps([self.payload(str(uuid4()), latest_record_end_at=None)]).encode(),
        ):
            result = await self.client.post(WEBHOOK, content=raw, headers={"X-Body-Signature": self.signature(raw)})
            self.assertEqual(result.status_code, 422, result.text)
            self.assertEqual(result.json()["error"]["code"], "PROVIDER_EVENT_INVALID")

    async def test_signed_duplicate_and_simulator_coexist(self):
        row = await self.begin()
        notification = self.payload(row.provider_user_id)
        response = await self.webhook(notification, indent=2)
        self.assertEqual(response.status_code, 200, response.text)
        response = await self.webhook(notification, sort_keys=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.outbound), 2)
        self.assertEqual((await self.counts())[1], 1)
        # Otra notificación puede incluir la misma muestra.
        second = notification | {"event_id": uuid4().hex}
        self.assertEqual((await self.webhook(second)).status_code, 200)
        self.assertEqual((await self.counts())[1], 1)
        vitals_path = self.path.removesuffix("/wearable") + "/vitals"
        batch = {"source": "simulator", "readings": [{
            "client_id": str(uuid4()), "type": "heart_rate", "value": 70,
            "measured_at": notification["earliest_record_start_at"],
        }]}
        with patch.dict(os.environ, {"WEARABLE_SIMULATOR_ENABLED": "true"}):
            simulator = await self.client.post(vitals_path + "/batch", json=batch, headers=self.headers())
        self.assertEqual(simulator.status_code, 200, simulator.text)
        result = await self.client.get(vitals_path, headers=self.headers())
        self.assertEqual({reading["source"] for reading in result.json()["items"]}, {"simulator", "wearable"})
        self.assertTrue(all(not reading["clinical_verified"] for reading in result.json()["items"]))
        async with self.sessions() as db:
            saved = await db.scalar(select(VitalReading).where(
                VitalReading.patient_id == self.patient.id, VitalReading.source == "wearable",
            ))
            self.assertEqual((saved.provider, saved.author_id), ("spike", self.users["elder"].id))
        status = await self.client.get(self.path + "/status", headers=self.headers())
        self.assertEqual(status.json()["status"], "active")
        self.assertIsNotNone(status.json()["last_sync_at"])

    async def test_spike_outside_threshold_reaches_doctor_once(self):
        from unittest.mock import AsyncMock
        from app.features.spike_client import Sample
        from app.models.dose_alert import DoseAlert

        row = await self.begin()
        event = self.payload(row.provider_user_id)
        measured = datetime.now(timezone.utc)
        sample = Sample(kind='heart_rate', unit='bpm', value=210, measured_at=measured)
        with patch.object(SpikeClient, 'samples', new=AsyncMock(return_value=[sample])),              patch('app.jobs.dose_alerts.dispatch_pending', new_callable=AsyncMock) as notify:
            self.assertEqual((await self.webhook(event)).status_code, 200)
            self.assertEqual((await self.webhook(event | {'event_id': uuid4().hex})).status_code, 200)
        notify.assert_awaited_once()
        path = self.path.removesuffix('/wearable') + '/vitals/latest'
        latest = await self.client.get(path, headers=self.headers('doctor'))
        self.assertEqual(latest.status_code, 200, latest.text)
        self.assertEqual([(r['source'], r['out_of_range']) for r in latest.json()['items']],
                         [('wearable', True)])
        self.assertFalse(latest.json()['can_simulate'])
        inbox = await self.client.get('/api/v1/notifications', headers=self.headers('doctor'))
        self.assertEqual(inbox.status_code, 200, inbox.text)
        self.assertTrue(any(row['view'] == 'dose_alerts' for row in inbox.json()['items']))
        async with self.sessions() as db:
            alerts = list(await db.scalars(select(DoseAlert).where(DoseAlert.kind == 'vital')))
        self.assertEqual(len(alerts), 1)

    async def test_webhook_without_event_id_deduplicates(self):
        row = await self.begin()
        notification = self.payload(row.provider_user_id)
        del notification["event_id"]
        self.assertEqual((await self.webhook(notification)).status_code, 200)
        self.assertEqual((await self.webhook(notification, indent=2)).status_code, 200)
        self.assertEqual(len(self.outbound), 2)

    async def test_unknown_pending_and_provider_revoked_are_ignored(self):
        row = await self.begin(activate=False)
        self.assertEqual((await self.webhook(self.payload(str(uuid4())))).status_code, 200)
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id))).status_code, 200)
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id, "provider_integration_created"))).status_code, 200)
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id, "provider_integration_deleted"))).status_code, 200)
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id))).status_code, 200)
        self.assertEqual(self.outbound, [])
        result = await self.client.get(self.path + "/status", headers=self.headers())
        self.assertEqual(result.json()["status"], "revoked")

    async def test_consent_revoked_stops_ingestion_even_after_regrant(self):
        row = await self.begin()
        for _ in range(2):
            result = await self.client.delete(self.path + "/consent", headers=self.headers())
            self.assertEqual(result.status_code, 204, result.text)
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id))).status_code, 200)
        session = await self.client.post(self.path + "/spike-session", headers=self.headers())
        self.assertEqual(session.json()["error"]["code"], "CONSENT_REQUIRED")
        await self.client.post(self.path + "/consent", headers=self.headers())
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id))).status_code, 200)
        self.assertEqual(self.outbound, [])
        self.assertEqual((await self.counts())[1], 0)

    async def test_policy_change_requires_explicit_regrant(self):
        row = await self.begin()
        self.settings = configuration(consent_policy_version="fixture-policy-v2")
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id))).status_code, 200)
        self.assertEqual(self.outbound, [])
        result = await self.client.post(self.path, headers=self.headers())
        self.assertEqual(result.json()["error"]["code"], "CONSENT_REQUIRED")
        await self.begin_new_policy(row)

    async def begin_new_policy(self, row):
        self.assertEqual((await self.client.post(self.path + "/consent", headers=self.headers())).status_code, 200)
        self.assertEqual((await self.client.post(self.path, headers=self.headers())).json()["status"], "pending")
        async with self.sessions() as db:
            self.assertEqual((await db.get(WearableConnection, row.id)).status, "revoked")

    async def test_sdk_connection_requires_current_consent_and_open_link(self):
        path = self.path + "/spike-connection"
        missing = await self.client.post(path, headers=self.headers())
        self.assertEqual((missing.status_code, missing.json()["error"]["code"]), (409, "CONSENT_REQUIRED"))
        await self.client.post(self.path + "/consent", headers=self.headers())
        unlinked = await self.client.post(path, headers=self.headers())
        self.assertEqual((unlinked.status_code, unlinked.json()["error"]["code"]), (409, "WEARABLE_NOT_LINKED"))
        row = await self.begin(activate=False)
        response = await self.client.post(path, headers=self.headers())
        key = FIXTURE["spike_api_key"]
        signature = hmac.digest(key.encode(), row.provider_user_id.encode(), "sha256").hex()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.json(), {"application_id": FIXTURE["spike_app_id"],
                                          "end_user_id": row.provider_user_id, "signature": signature})
        self.assertNotIn(key, response.text)
        self.assertNotIn(signature, self.caplog.text)
        self.assertEqual(self.outbound, [])
        self.settings = configuration(consent_policy_version="fixture-policy-v2")
        expired = await self.client.post(path, headers=self.headers())
        self.assertEqual(expired.json()["error"]["code"], "CONSENT_REQUIRED")

    async def test_session_returns_only_token_and_refuses_persistent_or_wrong_subject(self):
        await self.begin(activate=False)
        path = self.path + "/spike-session"
        result = await self.client.post(path, headers=self.headers())
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(set(result.json()), {"access_token"})
        self.assertEqual(result.headers["cache-control"], "private, no-store")
        self.send_expiry = False
        result = await self.client.post(path, headers=self.headers())
        self.assertEqual(result.json()["error"]["code"], "PROVIDER_SHORT_SESSION_UNAVAILABLE")
        self.send_expiry = True
        self.token_subject = str(uuid4())
        result = await self.client.post(path, headers=self.headers())
        self.assertEqual(result.status_code, 502)
        self.assertNotIn("access_token", result.json())

    async def test_invalid_sample_and_provider_failure_do_not_complete_event(self):
        row = await self.begin()
        payload = self.payload(row.provider_user_id)
        initial = await self.counts()
        for value, unit in ((True, "bpm"), ("83", "bpm"), (-1, "bpm"), (83, "wrong"), (1_000_001, "bpm")):
            self.sample_value, self.sample_unit = value, unit
            result = await self.webhook(payload)
            self.assertEqual(result.status_code, 502, result.text)
            self.assertEqual(await self.counts(), initial)
        self.sample_value, self.sample_unit = 83, "bpm"
        self.series_status = 503
        self.assertEqual((await self.webhook(payload)).status_code, 502)
        self.series_status = 200
        self.pull_providers = None
        self.pull_measured_at = None
        self.pull_oversize = None
        self.on_userinfo = None
        self.assertEqual((await self.webhook(payload)).status_code, 200)
        self.assertEqual((await self.counts())[1], 1)

    async def test_health_payload_and_values_are_absent_from_logs(self):
        row = await self.begin()
        self.caplog.set_level(logging.INFO)
        payload = self.payload(row.provider_user_id, extra="fixture-health-payload-marker")
        self.assertEqual((await self.webhook(payload)).status_code, 200)
        self.sample_value = "fixture-invalid-health-value"
        self.assertEqual((await self.webhook(self.payload(row.provider_user_id))).status_code, 502)
        for marker in (
            "fixture-health-payload-marker", "83.12563", "fixture-invalid-health-value",
            row.provider_user_id, "from_timestamp", FIXTURE["spike_api_key"], FIXTURE["spike_webhook_secret"],
        ):
            self.assertNotIn(marker, self.caplog.text)

    @unittest.skipUnless(POSTGRES_DSN, "requiere PostgreSQL 16 desechable migrado")
    async def test_postgres_enforces_single_active_connection(self):
        row = await self.begin()
        async with self.sessions() as db:
            active = await db.get(WearableConnection, row.id)
            self.assertEqual(active.status, "active")
            second = WearableConnection(
                patient_id=row.patient_id, consent_id=row.consent_id, provider="spike",
                provider_user_id=uuid4().hex, status="pending", linked_by=row.linked_by,
                linked_at=datetime.now(NOW),
            )
            db.add(second)
            await db.flush()
            second.status = "active"
            with self.assertRaisesRegex(IntegrityError, "uq_wearable_active_patient"):
                await db.flush()
