import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import JSON, event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token
from app.features.routine import UTC
from app.main import app
from app.models.enums import RoleType
from app.models.medication import Medication, ScheduledDose
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.routine import RoutineActivity
from app.models.shared_care import CareControl
from app.models.user import User


class CircleOverviewTests(unittest.IsolatedAsyncioTestCase):
    today = date(2026, 11, 23)
    midnight = datetime(2026, 11, 23, 3, tzinfo=UTC)

    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)

        @event.listens_for(engine.sync_engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        for name in ("conditions", "extra"):
            self.enterContext(patch.object(Patient.__table__.c[name], "type", JSON()))
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def database():
            async with self.sessions() as db:
                yield db

        self.enterContext(patch.dict(app.dependency_overrides, {get_db: database}))
        self.enterContext(patch.dict(_hits, clear=True))
        clock = self.enterContext(patch("app.features.circle_overview.datetime", wraps=datetime))
        # Ya es martes en UTC, todavía es lunes en Santiago.
        instant = datetime(2026, 11, 24, 2, 30, tzinfo=UTC)
        clock.now.side_effect = lambda tz: instant.astimezone(tz)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ))
        self.patient, self.other = uuid4(), uuid4()
        self.users = {}
        self.plans = {}
        async with self.sessions() as db:
            for role in (*RoleType, "outsider"):
                self.users[role] = uuid4()
                db.add(User(id=self.users[role], full_name=str(role), email=f"{role}@example.invalid",
                            password_hash="unused", profile_role=RoleType.FAMILY if role == "outsider" else role,
                            account_kind="assisted" if role == RoleType.ELDER else "standard"))
            for pid in (self.patient, self.other):
                db.add(Patient(id=pid, full_name="Ficha ficticia", birth_date=date(1950, 1, 1), conditions=[]))
            await db.flush()
            for role in RoleType:
                db.add(PatientMember(patient_id=self.patient, user_id=self.users[role], role=role))
            for pid in (self.patient, self.other):
                self.plans[pid] = uuid4()
                db.add(Medication(id=self.plans[pid], patient_id=pid, author_id=self.users[RoleType.FAMILY],
                                  client_id=uuid4(), request_hash="qa", name="Plan", dose="Plan",
                                  start_date=self.today, times=["08:00"], days_of_week=[0]))
            await db.commit()

    async def fetch(self, role=RoleType.FAMILY, patient=None):
        headers = {"Authorization": "Bearer " + create_access_token(self.users[role])} if role else {}
        return await self.client.get(f"/api/v1/patients/{patient or self.patient}/overview", headers=headers)

    def activity(self, minute, title, *, done=False, pid=None):
        instant = self.midnight + timedelta(minutes=minute)
        return RoutineActivity(patient_id=pid or self.patient, author_id=self.users[RoleType.FAMILY],
                               client_id=uuid4(), title=title, scheduled_at=instant,
                               completed_at=instant if done else None)

    def dose(self, minute, name, *, status="pending", pid=None):
        pid = pid or self.patient
        return ScheduledDose(patient_id=pid, medication_id=self.plans[pid], plan_version=1,
                             name=name, dose="Texto registrado", instructions="Privado",
                             scheduled_at=self.midnight + timedelta(minutes=minute), status=status)

    def control(self, days, notes, *, pid=None):
        return CareControl(patient_id=pid or self.patient, author_id=self.users[RoleType.FAMILY],
                           control_date=self.today + timedelta(days=days), notes=notes)

    async def save(self, *rows):
        async with self.sessions() as db:
            db.add_all(rows)
            await db.commit()

    async def test_today_filters_roles_and_local_midnight(self):
        await self.save(self.activity(0, "Paseo"), self.dose(1439, "Toma"),
                        self.activity(-1, "Ayer"), self.activity(1440, "Mañana"),
                        self.activity(30, "Completa", done=True), self.dose(-1, "Ayer"),
                        self.dose(1440, "Mañana"), self.dose(11, "Hecha", status="taken"),
                        self.dose(12, "Omitida", status="omitted"), self.dose(13, "Anulada", status="cancelled"),
                        self.control(-1, "Pasado"), self.control(0, "Hoy"), self.control(1, "Mañana"))
        for role in RoleType:
            with self.subTest(role=role):
                response = await self.fetch(role)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")
                data = response.json()
                self.assertEqual(data["date"], self.today.isoformat())
                self.assertIs(data["agenda_available"], role != RoleType.DOCTOR)
                self.assertEqual(data["activities"], [] if role == RoleType.DOCTOR else
                                 [{"activity_time": "00:00", "title": "Paseo"}])
                self.assertEqual(data["doses"], [{"time": "23:59", "name": "Toma", "dose": "Texto registrado"}])
                self.assertEqual(data["next_control"], {"date": "2026-11-23", "notes": "Hoy"})
                self.assertFalse(data["more_activities"])
                self.assertFalse(data["more_doses"])
                self.assertIn("indicación registrada", data["scope"])

    async def test_limits_order_and_nearest_future_control(self):
        await self.save(self.control(6, "Después"), self.control(2, "Primero"), self.control(-1, "Pasado"))
        for minute in reversed(range(5)):
            await self.save(self.activity(minute, str(minute)), self.dose(minute, str(minute)))
        first = (await self.fetch()).json()
        self.assertFalse(first["more_activities"])
        self.assertFalse(first["more_doses"])
        await self.save(self.activity(6, "Sexta"), self.dose(6, "Sexta"))
        data = (await self.fetch()).json()
        self.assertEqual([r["title"] for r in data["activities"]], list("01234"))
        self.assertEqual([r["name"] for r in data["doses"]], list("01234"))
        self.assertTrue(data["more_activities"])
        self.assertTrue(data["more_doses"])
        self.assertEqual(data["next_control"], {"date": "2026-11-25", "notes": "Primero"})

    async def test_empty_circle_isolated_from_other_records(self):
        await self.save(self.activity(10, "Ajena", pid=self.other), self.dose(10, "Ajena", pid=self.other),
                        self.control(0, "Ajeno", pid=self.other))
        data = (await self.fetch()).json()
        self.assertTrue(data["agenda_available"])
        self.assertEqual(data["activities"], [])
        self.assertEqual(data["doses"], [])
        self.assertIsNone(data["next_control"])
        self.assertFalse(data["more_activities"])
        self.assertFalse(data["more_doses"])

    async def test_access_errors_do_not_disclose_existence(self):
        self.assertEqual((await self.fetch(role=None)).status_code, 401)
        for pid in (self.patient, uuid4()):
            result = await self.fetch("outsider", pid)
            self.assertEqual(result.status_code, 403)
            error = result.json()["error"]
            if pid == self.patient:
                expected = (error["code"], error["message"])
            else:
                self.assertEqual((error["code"], error["message"]), expected)

    async def test_section_failure_preserves_other_data_and_access_checks(self):
        await self.save(self.dose(8, "Registrada"), self.control(1, "Agendado"))
        async with self.sessions() as db:
            await db.execute(text("DROP TABLE routine_activities"))
            await db.commit()
        data = (await self.fetch()).json()
        self.assertEqual(data["activities"], [])
        self.assertTrue(data["agenda_available"])
        self.assertIn("sin verificar: actividades", data["scope"])
        self.assertEqual(data["doses"][0]["name"], "Registrada")
        self.assertEqual(data["next_control"]["notes"], "Agendado")
        self.assertEqual((await self.fetch("outsider")).status_code, 403)
