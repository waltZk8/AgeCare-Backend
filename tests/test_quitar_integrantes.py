"""La familia titular puede sacar integrantes y el acceso se corta al instante."""
import unittest
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import httpx
from sqlalchemy import JSON, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.main import app
from app.models.circle import CircleInvitation, CircleMessage
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.user import User


class RemoveMemberTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        for key in ("conditions", "extra"):
            column = Patient.__table__.c[key]
            self.addCleanup(setattr, column, "type", column.type)
            column.type = JSON()
        async with engine.begin() as db:
            await db.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def database():
            async with self.sessions() as db:
                yield db

        previous = dict(app.dependency_overrides)
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(previous)))
        app.dependency_overrides[get_db] = database
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agecare.test")
        self.addAsyncCleanup(self.client.aclose)

        people = (("owner", RoleType.FAMILY, True), ("family", RoleType.FAMILY, False),
                  ("caregiver", RoleType.CAREGIVER, False), ("doctor", RoleType.DOCTOR, False),
                  ("elder", RoleType.ELDER, False))
        async with self.sessions() as db:
            self.patient = Patient(id=uuid4(), full_name="Persona ficticia", birth_date=date(1950, 1, 1))
            self.other = Patient(id=uuid4(), full_name="Otra ficticia", birth_date=date(1951, 1, 1))
            db.add_all([self.patient, self.other])
            self.users, self.members = {}, {}
            for name, role, owner in people:
                user = User(id=uuid4(), full_name=name, email=f"{name}@example.test",
                            password_hash="fixture-only", email_verified=True, profile_role=role)
                self.users[name] = user
                db.add(user)
                self.members[name] = PatientMember(
                    id=uuid4(), patient_id=self.patient.id, user_id=user.id, role=role, is_owner=owner)
                db.add(self.members[name])
            self.foreign = PatientMember(id=uuid4(), patient_id=self.other.id,
                                         user_id=self.users["caregiver"].id, role=RoleType.CAREGIVER, is_owner=False)
            db.add(self.foreign)
            db.add(CircleMessage(patient_id=self.patient.id, author_id=self.users["caregiver"].id,
                                 author_role=RoleType.CAREGIVER, text="Turno entregado"))
            db.add(CircleInvitation(patient_id=self.patient.id, created_by=self.users["owner"].id,
                                    email="caregiver@example.test", role=RoleType.CAREGIVER, token_hash="a" * 64,
                                    expires_at=datetime.now(timezone.utc) + timedelta(days=7)))
            await db.commit()
        self.base = f"/api/v1/patients/{self.patient.id}"

    def headers(self, name):
        return {"Authorization": "Bearer " + create_access_token(self.users[name].id)}

    def remove(self, who, target, base=None):
        return self.client.delete(f"{base or self.base}/members/{self.members[target].id}", headers=self.headers(who))

    async def test_owner_removes_caregiver_and_history_stays(self):
        self.assertEqual((await self.client.get(self.base + "/messages", headers=self.headers("caregiver"))).status_code, 200)
        response = await self.remove("owner", "caregiver")
        self.assertEqual(response.status_code, 204, response.text)
        for path in ("/messages", "/members"):
            denied = await self.client.get(self.base + path, headers=self.headers("caregiver"))
            self.assertEqual(denied.status_code, 403, path)
        messages = await self.client.get(self.base + "/messages", headers=self.headers("owner"))
        self.assertIn("Turno entregado", messages.text)
        async with self.sessions() as db:
            self.assertIsNotNone(await db.get(PatientMember, self.foreign.id))
            invitation = await db.scalar(select(CircleInvitation))
            self.assertLessEqual(invitation.expires_at.replace(tzinfo=timezone.utc), datetime.now(timezone.utc))

    async def test_only_the_family_owner_can_remove(self):
        for who in ("family", "caregiver", "doctor", "elder"):
            target = "doctor" if who != "doctor" else "caregiver"
            self.assertEqual((await self.remove(who, target)).status_code, 403, who)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(PatientMember)), 6)

    async def test_owner_and_foreign_members_are_protected(self):
        self.assertEqual((await self.remove("owner", "owner")).status_code, 409)
        foreign = await self.client.delete(f"{self.base}/members/{self.foreign.id}", headers=self.headers("owner"))
        self.assertEqual(foreign.status_code, 404)
        other = await self.remove("owner", "caregiver", f"/api/v1/patients/{self.other.id}")
        self.assertEqual(other.status_code, 403)

    async def test_owner_removes_elder_with_email_account(self):
        response = await self.remove("owner", "elder")
        self.assertEqual(response.status_code, 204, response.text)
        denied = await self.client.get(self.base + "/members", headers=self.headers("elder"))
        self.assertEqual(denied.status_code, 403)

    async def test_listing_marks_who_can_be_removed(self):
        mine = (await self.client.get(self.base + "/members", headers=self.headers("owner"))).json()["items"]
        removable = {item["full_name"] for item in mine if item.get("member_id")}
        self.assertEqual(removable, {"family", "caregiver", "doctor", "elder"})
        theirs = (await self.client.get(self.base + "/members", headers=self.headers("caregiver"))).json()["items"]
        self.assertFalse([item for item in theirs if item.get("member_id")])
