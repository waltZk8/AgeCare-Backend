import base64
import io
import unittest
from datetime import date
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
