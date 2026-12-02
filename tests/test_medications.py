import base64
import io
import asyncio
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
from app.models.medication import ScheduledDose
from app.models.shared_care import CirclePhoto, PhotoStorageLock


def picture(size=(8, 8)):
    image = Image.new("RGB", size, color="#3545b4")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class MedicationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = hash_password("Synthetic123!")

    async def asyncSetUp(self):
        _hits.clear()
        from datetime import datetime as RealDateTime, timezone

        class FixedDateTime(RealDateTime):
            @classmethod
            def now(cls, tz=None):
                instant = RealDateTime(2026, 11, 5, 12, 0, tzinfo=timezone.utc)
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

        self.fixed_clock = FixedDateTime
        self.clock = patch("app.features.medications.datetime", FixedDateTime)
        self.clock.start()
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
        self.clock.stop()
        app.dependency_overrides.clear()
        _hits.clear()
        await self.client.aclose()
        await self.engine.dispose()
        for key, value in self.original.items():
            Patient.__table__.c[key].type = value

    def headers(self, role):
        return {"Authorization": "Bearer " + create_access_token(self.users[role].id)}

    def plan(self, **changes):
        from app.features.routine import SANTIAGO, UTC
        from app.features.medications import datetime

        today = datetime.now(UTC).astimezone(SANTIAGO).date().isoformat()
        return dict(
            name="Medicamento ficticio QA",
            dose="Indicación ficticia: no administrar",
            instructions="Solo pruebas",
            times=["00:01", "23:59"],
            start_date=today,
            client_id=str(uuid4()),
            **changes,
        )

    async def create(self, role="family", **changes):
        return await self.client.post(
            self.path + "/medications",
            headers=self.headers(role),
            json=self.plan(**changes),
        )

    async def test_roles_and_idempotent_creation(self):
        payload = self.plan()
        for role in ["caregiver", "elder", "outsider"]:
            self.assertEqual(
                (
                    await self.client.post(
                        self.path + "/medications",
                        headers=self.headers(role),
                        json=payload,
                    )
                ).status_code,
                403,
            )
        first = await self.client.post(
            self.path + "/medications", headers=self.headers("family"), json=payload
        )
        self.assertEqual(first.status_code, 201, first.text)
        again = await self.client.post(
            self.path + "/medications", headers=self.headers("family"), json=payload
        )
        self.assertEqual(first.json()["medication_id"], again.json()["medication_id"])
        payload["dose"] = "Cambio de contenido"
        self.assertEqual(
            (
                await self.client.post(
                    self.path + "/medications",
                    headers=self.headers("family"),
                    json=payload,
                )
            ).status_code,
            409,
        )
        self.assertEqual((await self.create("doctor")).status_code, 201)
        for role in ["family", "doctor", "caregiver", "elder"]:
            response = await self.client.get(
                self.path + "/medications", headers=self.headers(role)
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["can_edit"], role in ["family", "doctor"])
            self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(
            (
                await self.client.get(
                    self.path + "/medications", headers=self.headers("outsider")
                )
            ).status_code,
            403,
        )

    async def test_dose_logging_is_caregiver_only_and_not_duplicated(self):
        created = await self.create()
        self.assertEqual(created.status_code, 201, created.text)
        doses = (
            await self.client.get(
                self.path + "/doses", headers=self.headers("caregiver")
            )
        ).json()["items"]
        dose = doses[0]
        self.assertTrue(dose["can_log"])
        for role in ["elder", "caregiver", "family", "doctor"]:
            listing = (await self.client.get(
                self.path + "/doses", headers=self.headers(role)
            )).json()
            self.assertEqual(listing["can_receive_medication_reminders"], role in ["elder", "caregiver"])
            self.assertEqual(listing["can_record_doses"], role == "caregiver")
        with patch("app.features.routine.datetime", self.fixed_clock):
            for role in ["elder", "caregiver", "family"]:
                reminders = (await self.client.get(
                    self.path + "/reminders", headers=self.headers(role)
                )).json()
                kinds = {item["kind"] for item in reminders["entries"]}
                self.assertEqual("dose" in kinds, role in ["elder", "caregiver"])
        read_url = "/api/v1/doses/" + dose["dose_id"]
        elder = await self.client.get(read_url, headers=self.headers("elder"))
        self.assertEqual(elder.status_code, 200)
        self.assertEqual(elder.json()["instructions"], "Solo pruebas")
        self.assertFalse(elder.json()["can_log"])
        for role in ["family", "doctor", "outsider"]:
            self.assertEqual((await self.client.get(read_url, headers=self.headers(role))).status_code, 403)
        url = "/api/v1/doses/" + dose["dose_id"] + "/log"
        payload = {"status": "omitted", "reason": "Prueba ficticia", "version": 1}
        for role in ["family", "doctor", "elder", "outsider"]:
            self.assertEqual(
                (
                    await self.client.post(
                        url, headers=self.headers(role), json=payload
                    )
                ).status_code,
                403,
            )
        logged = await self.client.post(
            url, headers=self.headers("caregiver"), json=payload
        )
        self.assertEqual(logged.status_code, 200, logged.text)
        closed = await self.client.get(read_url, headers=self.headers("elder"))
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.json()["reminder_status"], "recorded")
        self.assertEqual(closed.json()["time"], dose["time"])
        self.assertEqual((await self.client.get(read_url, headers=self.headers("outsider"))).status_code, 403)
        self.assertEqual(logged.json()["version"], 2)
        repeat = await self.client.post(
            url, headers=self.headers("caregiver"), json=payload
        )
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.json()["version"], 2)
        payload["status"] = "taken"
        self.assertEqual(
            (
                await self.client.post(
                    url, headers=self.headers("caregiver"), json=payload
                )
            ).status_code,
            409,
        )
        future_dose = doses[-1]
        self.assertEqual(
            (await self.client.post(
                "/api/v1/doses/" + future_dose["dose_id"] + "/log",
                headers=self.headers("caregiver"),
                json={"status": "taken", "version": 1},
            )).status_code,
            409,
        )
        plan_id = created.json()["medication_id"]
        await self.client.post(
            self.path + "/medications/" + plan_id + "/discontinue",
            headers=self.headers("family"), json={"version": 1},
        )
        suspended = await self.client.get(
            "/api/v1/doses/" + future_dose["dose_id"], headers=self.headers("elder"),
        )
        self.assertEqual(suspended.json()["reminder_status"], "suspended")
        self.assertEqual(suspended.json()["time"], future_dose["time"])

    async def test_expired_horizon_is_extended_by_both_reads_without_backfill(self):
        from datetime import timedelta, timezone
        from app.features.medications import datetime

        self.assertEqual((await self.create()).status_code, 201)
        old = datetime.now(timezone.utc)
        future = old + timedelta(days=20)

        class Later(self.fixed_clock):
            @classmethod
            def now(cls, tz=None):
                return future.astimezone(tz) if tz else future.replace(tzinfo=None)

        async with self.sessions() as db:
            before = set(await db.scalars(select(ScheduledDose.id)))
        headers = self.headers("elder")
        with patch("app.features.medications.datetime", Later), patch("app.features.routine.datetime", Later):
            # Different entry points can be the first reader after weeks offline.
            urls = [self.path + "/doses", self.path + "/reminders"] * 2
            reads = await asyncio.gather(*(self.client.get(url, headers=headers) for url in urls))
            for response in reads:
                self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(reads[0].json()["items"])
            self.assertTrue(any(row["kind"] == "dose" for row in reads[1].json()["entries"]))
            async with self.sessions() as db:
                new_rows = [row for row in await db.scalars(select(ScheduledDose)) if row.id not in before]
            self.assertEqual(len(new_rows), 27)
            self.assertTrue(all(row.scheduled_at.replace(tzinfo=timezone.utc) >= future for row in new_rows))
            self.assertEqual(len({row.scheduled_at for row in new_rows}), len(new_rows))
            with patch("app.features.medications.generate_doses", new_callable=AsyncMock) as generator:
                await self.client.get(self.path + "/doses?page=2", headers=headers)
                generator.assert_not_awaited()

    async def test_edit_conflict_and_historical_snapshot(self):
        created = await self.create()
        plan = created.json()
        mid = plan["medication_id"]
        old = (
            await self.client.get(
                self.path + "/doses", headers=self.headers("caregiver")
            )
        ).json()["items"][0]
        await self.client.post(
            "/api/v1/doses/" + old["dose_id"] + "/log",
            headers=self.headers("caregiver"),
            json={"status": "omitted", "reason": "QA", "version": 1},
        )
        payload = {
            k: v
            for k, v in plan.items()
            if k
            in [
                "name",
                "dose",
                "instructions",
                "times",
                "days_of_week",
                "start_date",
                "end_date",
                "version",
            ]
        }
        payload["dose"] = "Nueva indicación ficticia"
        response = await self.client.patch(
            self.path + "/medications/" + mid,
            headers=self.headers("doctor"),
            json=payload,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["version"], 2)
        self.assertEqual(
            (
                await self.client.patch(
                    self.path + "/medications/" + mid,
                    headers=self.headers("family"),
                    json=payload,
                )
            ).status_code,
            409,
        )
        self.assertEqual(
            (
                await self.client.patch(
                    self.path + "/medications/" + mid,
                    headers=self.headers("caregiver"),
                    json={**payload, "version": 2},
                )
            ).status_code,
            403,
        )
        rows = (
            await self.client.get(self.path + "/doses", headers=self.headers("family"))
        ).json()["items"]
        historic = next(d for d in rows if d["dose_id"] == old["dose_id"])
        self.assertEqual(historic["dose"], plan["dose"])
        self.assertEqual(historic["status"], "omitted")
        self.assertTrue(any(d["dose"] == payload["dose"] for d in rows))

    async def test_generator_idempotent_and_preserves_records(self):
        from app.features.medications import ensure_horizon
        from app.models.medication import ScheduledDose
        from sqlalchemy import func

        await self.create()
        async with self.sessions() as db:
            before = await db.scalar(select(func.count()).select_from(ScheduledDose))
            await ensure_horizon(db)
            await ensure_horizon(db)
            after = await db.scalar(select(func.count()).select_from(ScheduledDose))
            self.assertEqual(before, after)

    async def test_validation_and_archive_block_access(self):
        for field, value in [
            ("times", ["25:00"]),
            ("times", ["09:00", "09:00"]),
            ("days_of_week", [7]),
            ("dose", "   "),
            ("end_date", "1999-01-01"),
        ]:
            payload = self.plan()
            payload[field] = value
            self.assertEqual(
                (
                    await self.client.post(
                        self.path + "/medications",
                        headers=self.headers("family"),
                        json=payload,
                    )
                ).status_code,
                422,
            )
        async with self.sessions() as db:
            from datetime import datetime, timezone

            patient = await db.get(Patient, self.patient.id)
            patient.archived_at = datetime.now(timezone.utc)
            await db.commit()
        self.assertEqual(
            (
                await self.client.get(
                    self.path + "/medications", headers=self.headers("family")
                )
            ).status_code,
            403,
        )
        self.assertEqual((await self.create()).status_code, 403)
