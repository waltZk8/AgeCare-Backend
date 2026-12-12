import base64
import io
import unittest
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
from PIL import Image
from sqlalchemy import JSON, event, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.main import app
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import hash_password, create_access_token
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.user import User
from app.models.enums import RoleType
from app.models.shared_care import CirclePhoto, PhotoStorageLock
from app.models.vital import VitalReading
from app.models.vital_threshold import VitalThreshold


def picture(size=(8, 8)):
    image = Image.new("RGB", size, color="#3545b4")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class VitalsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = hash_password("Synthetic123!")

    async def asyncSetUp(self):
        _hits.clear()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")

        @event.listens_for(self.engine.sync_engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        self.original = {
            key: Patient.__table__.c[key].type for key in ["conditions", "extra"]
        }
        for key in self.original:
            Patient.__table__.c[key].type = JSON()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.enterContext(patch('app.core.database.AsyncSessionLocal', self.sessions))
        self.enterContext(patch('app.jobs.dose_alerts.notify_members', new=AsyncMock()))

        async def database():
            async with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = database
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )
        async with self.sessions() as db:
            self.users = {}
            for role in ["family", "caregiver", "doctor", "elder", "outsider"]:
                user = User(
                    id=uuid4(),
                    full_name="Cuenta ficticia " + role,
                    email=role + "@example.com",
                    password_hash=self.password,
                    profile_role=(
                        RoleType.FAMILY if role == "outsider" else RoleType(role)
                    ),
                    email_verified=True,
                )
                self.users[role] = user
                db.add(user)
            self.patient = Patient(
                id=uuid4(),
                full_name="Persona ficticia",
                birth_date=date(1950, 1, 1),
                conditions=[],
            )
            db.add(self.patient)
            db.add(PhotoStorageLock(id=1))
            await db.flush()
            for role, user in self.users.items():
                if role != "outsider":
                    db.add(
                        PatientMember(
                            patient_id=self.patient.id,
                            user_id=user.id,
                            role=RoleType(role),
                            is_owner=role == "family",
                        )
                    )
            await db.commit()
        self.path = f"/api/v1/patients/{self.patient.id}"

    async def asyncTearDown(self):
        app.dependency_overrides.clear()
        _hits.clear()
        await self.client.aclose()
        await self.engine.dispose()
        for key, value in self.original.items():
            Patient.__table__.c[key].type = value

    def headers(self, role):
        return {"Authorization": "Bearer " + create_access_token(self.users[role].id)}

    async def summary(self, role="family", days=7):
        return await self.client.get(
            self.path + "/vitals/summary", headers=self.headers(role), params={"days": days},
        )

    async def seed_summary(self, readings, *, thresholds=False):
        async with self.sessions() as db:
            for kind, value, source, at in readings:
                db.add(VitalReading(
                    patient_id=self.patient.id, author_id=self.users["family"].id, client_id=uuid4(),
                    type=kind, value=value, source=source, measured_at=at,
                    unit={"heart_rate": "bpm", "spo2": "%", "steps": "pasos"}[kind],
                ))
            if thresholds:
                db.add(VitalThreshold(patient_id=self.patient.id, heart_min=55, heart_max=95))
            await db.commit()

    async def test_summary_rejects_other_circle(self):
        self.assertEqual((await self.summary("outsider")).status_code, 403)

    async def test_summary_empty_all_allowed_roles_and_days_bounds(self):
        for role in ("family", "caregiver", "doctor", "elder"):
            response = await self.summary(role)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            data = response.json()
            self.assertEqual(data["items"], [])
            self.assertEqual(len(data["summary"]["steps"]["days"]), 7)
            for sign in data["summary"].values():
                self.assertIsNone(sign["threshold"])
                self.assertEqual(sign["today_samples"], [])
                self.assertTrue(all(day["total"] is None for day in sign["days"]))
        self.assertEqual((await self.summary(days=8)).status_code, 422)

    async def test_summary_uses_santiago_days_thresholds_and_exact_statistics(self):
        # UTC ya cambió de fecha, Santiago todavía está en el 11.
        now = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)
        start = datetime(2026, 12, 11, 3, tzinfo=timezone.utc)
        await self.seed_summary([
            ("heart_rate", 50, "manual", start - timedelta(seconds=1)),
            ("heart_rate", 76, "wearable", start),
            ("heart_rate", 100, "manual", now - timedelta(seconds=10)),
            ("spo2", 89, "manual", now - timedelta(seconds=5)),
        ], thresholds=True)
        with patch("app.features.vitals.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            response = await self.summary(days=2)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        pulse = data["summary"]["heart_rate"]
        self.assertEqual(pulse["threshold"], {"min": 55, "max": 95})
        self.assertEqual([day["date"] for day in pulse["days"]], ["2026-12-10", "2026-12-11"])
        self.assertEqual([point["value"] for point in pulse["today_samples"]], [76, 100])
        self.assertEqual(pulse["days"][-2]["average"], 50)
        day = pulse["days"][-1]
        self.assertEqual((day["min"], day["max"], day["average"]), (76, 100, 88))
        latest = {row["type"]: row for row in data["items"]}
        self.assertTrue(latest["heart_rate"]["reading_id"])
        self.assertTrue(latest["heart_rate"]["out_of_range"])
        self.assertEqual(latest["heart_rate"]["source"], "manual")
        self.assertFalse(latest["heart_rate"]["clinical_verified"])

    async def test_summary_steps_total_uses_one_origin_per_day(self):
        now = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)
        await self.seed_summary([
            ("steps", 8, "wearable", now - timedelta(minutes=8)),
            ("steps", 12, "wearable", now - timedelta(minutes=5)),
            ("steps", 100, "manual", now - timedelta(minutes=1)),
            ("steps", 900, "simulator", now - timedelta(minutes=2)),
            ("steps", 32, "manual", now - timedelta(days=1)),
        ])
        with patch("app.features.vitals.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            response = await self.summary(days=2)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertIsNone(data["items"][0]["out_of_range"])
        steps = data["summary"]["steps"]
        self.assertEqual([(day["total"], day["source"]) for day in steps["days"]],
                         [(32, "manual"), (20, "wearable")])
        self.assertFalse(steps["has_simulated"])

    async def test_summary_and_latest_use_same_general_range_without_a_configured_threshold(self):
        now = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)
        await self.seed_summary([
            ("heart_rate", 58, "manual", now - timedelta(minutes=1)),
            ("spo2", 97, "manual", now - timedelta(minutes=1)),
            ("heart_rate", 76, "simulator", now - timedelta(days=1)),
        ])
        with patch("app.features.vitals.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            response = await self.summary(days=2)
        latest = await self.client.get(self.path + "/vitals/latest", headers=self.headers("family"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(latest.status_code, 200, latest.text)
        data = response.json()
        self.assertEqual(data["items"], latest.json()["items"])
        self.assertEqual({row["type"]: row["out_of_range"] for row in data["items"]},
                         {"heart_rate": True, "spo2": False})
        self.assertIsNone(data["summary"]["heart_rate"]["threshold"])
        self.assertIsNone(data["summary"]["spo2"]["threshold"])
        self.assertTrue(data["summary"]["heart_rate"]["has_simulated"])

    async def test_summary_caps_curve_without_changing_complete_daily_stats(self):
        now = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)
        await self.seed_summary([
            ("heart_rate", value, "manual", now - timedelta(minutes=120 - value))
            for value in range(120)
        ])
        with patch("app.features.vitals.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            response = await self.summary(days=1)
        self.assertEqual(response.status_code, 200, response.text)
        pulse = response.json()["summary"]["heart_rate"]
        points = pulse["today_samples"]
        self.assertEqual((len(points), points[0]["value"], points[-1]["value"]), (96, 0, 119))
        self.assertEqual(pulse["days"][0]["average"], 59.5)

    async def test_summary_omits_totals_when_row_budget_cuts_the_day(self):
        now = datetime(2026, 12, 12, 2, tzinfo=timezone.utc)
        await self.seed_summary([
            ("steps", 10, "manual", now - timedelta(minutes=offset))
            for offset in (1, 2, 3)
        ])
        with (
            patch("app.features.vitals.datetime", wraps=datetime) as clock,
            patch("app.features.vitals.MAX_SUMMARY_ROWS_PER_TYPE", 2),
        ):
            clock.now.return_value = now
            response = await self.summary(days=1)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["items"][0]["value"], 10)
        steps = data["summary"]["steps"]
        self.assertEqual(steps["today_samples"], [])
        self.assertFalse(steps["days"][0]["complete"])
        self.assertIsNone(steps["days"][0]["total"])

    def batch(self):
        from datetime import datetime, timezone

        return {
            "source": "simulator",
            "readings": [
                {
                    "client_id": str(uuid4()),
                    "type": "heart_rate",
                    "value": 72,
                    "measured_at": datetime.now(timezone.utc).isoformat(),
                }
            ],
        }

    async def test_ingestion_is_idempotent_and_source_is_not_clinical(self):
        with patch.dict("os.environ", {"WEARABLE_SIMULATOR_ENABLED": "true"}):
            payload = self.batch()
            first = await self.client.post(
                self.path + "/vitals/batch",
                headers=self.headers("caregiver"),
                json=payload,
            )
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json()["inserted"], 1)
            again = await self.client.post(
                self.path + "/vitals/batch",
                headers=self.headers("caregiver"),
                json=payload,
            )
            self.assertEqual(again.json()["duplicates"], 1)
            for role in ["family", "caregiver", "doctor", "elder"]:
                data = await self.client.get(
                    self.path + "/vitals/latest", headers=self.headers(role)
                )
                self.assertEqual(data.status_code, 200)
                self.assertFalse(data.json()["spike_connected"])
                self.assertIsNone(data.json()["wellbeing_status"])
                self.assertEqual(data.json()["items"][0]["source"], "simulator")
                self.assertFalse(data.json()["items"][0]["clinical_verified"])
                self.assertEqual(data.headers["cache-control"], "private, no-store")
            payload["readings"][0]["value"] = 75
            self.assertEqual(
                (
                    await self.client.post(
                        self.path + "/vitals/batch",
                        headers=self.headers("caregiver"),
                        json=payload,
                    )
                ).status_code,
                409,
            )

    async def test_permissions_and_disabled_by_default(self):
        for role in ["doctor", "outsider"]:
            self.assertEqual(
                (
                    await self.client.post(
                        self.path + "/vitals/batch",
                        headers=self.headers(role),
                        json=self.batch(),
                    )
                ).status_code,
                403,
            )
        with patch.dict("os.environ", {"WEARABLE_SIMULATOR_ENABLED": "false"}):
            self.assertEqual(
                (
                    await self.client.post(
                        self.path + "/vitals/batch",
                        headers=self.headers("family"),
                        json=self.batch(),
                    )
                ).status_code,
                409,
            )
        self.assertEqual(
            (
                await self.client.get(
                    self.path + "/vitals/latest", headers=self.headers("outsider")
                )
            ).status_code,
            403,
        )

    async def test_validation_and_no_partial_batch_on_conflict(self):
        with patch.dict("os.environ", {"WEARABLE_SIMULATOR_ENABLED": "true"}):
            original = self.batch()
            await self.client.post(
                self.path + "/vitals/batch",
                headers=self.headers("family"),
                json=original,
            )
            batch = self.batch()
            bad = dict(original["readings"][0], value=1)
            batch["readings"].append(bad)
            self.assertEqual(
                (
                    await self.client.post(
                        self.path + "/vitals/batch",
                        headers=self.headers("family"),
                        json=batch,
                    )
                ).status_code,
                409,
            )
            rows = (
                await self.client.get(
                    self.path + "/vitals", headers=self.headers("family")
                )
            ).json()["items"]
            self.assertEqual(len(rows), 1)
            for kind, value in [("spo2", 101), ("steps", 1.5), ("heart_rate", -1)]:
                payload = self.batch()
                payload["readings"][0].update(type=kind, value=value)
                self.assertEqual(
                    (
                        await self.client.post(
                            self.path + "/vitals/batch",
                            headers=self.headers("family"),
                            json=payload,
                        )
                    ).status_code,
                    422,
                )
            payload = self.batch()
            payload["source"] = "wearable"
            self.assertEqual(
                (
                    await self.client.post(
                        self.path + "/vitals/batch",
                        headers=self.headers("family"),
                        json=payload,
                    )
                ).status_code,
                422,
            )
