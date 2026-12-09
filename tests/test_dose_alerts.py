import unittest
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
from unittest.mock import AsyncMock, patch
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
import test_medications as shared
from app.core.config import get_settings
from app.jobs.dose_alerts import run_once
from app.models.dose_alert import DoseAlert
from app.models.medication import ScheduledDose
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.enums import RoleType
from app.features.routine import SANTIAGO

class DoseAlertTests(unittest.IsolatedAsyncioTestCase):
    password='synthetic-fixture-not-used-for-login'
    asyncTearDown=shared.MedicationTests.asyncTearDown
    headers=shared.MedicationTests.headers
    plan=shared.MedicationTests.plan
    create=shared.MedicationTests.create
    async def asyncSetUp(self):
        await shared.MedicationTests.asyncSetUp(self)
        self.now=datetime(2026,11,5,12,tzinfo=timezone.utc)
        self.push=AsyncMock()
        self.settings=get_settings().model_copy(update={'dose_alerts_enabled':True,'dose_alert_tolerance_minutes':60})
        self.enterContext(patch('app.jobs.dose_alerts.get_settings',return_value=self.settings))
        payload=self.plan();payload['times']=['08:00']
        response=await self.client.post(self.path+'/medications',headers=self.headers('family'),json=payload)
        self.assertEqual(response.status_code,201,response.text)
    async def scan(self, now=None):
        return await run_once(sessions=self.sessions,now=now or self.now,notify=self.push)
    async def alerts(self):
        async with self.sessions() as db:
            return list(await db.scalars(select(DoseAlert)))
    async def test_threshold_one_alert_per_dose_and_one_push_attempt(self):
        self.assertEqual(await self.scan(self.now-timedelta(seconds=1)),0)
        self.assertEqual(await self.scan(),1)
        self.assertEqual(await self.scan(self.now+timedelta(minutes=20)),0)
        self.push.assert_awaited_once_with(self.patient.id,None,'dose_alerts.read','dose')
        alerts=await self.alerts();self.assertEqual(len(alerts),1)
        async with self.sessions() as db:
            dose=await db.get(ScheduledDose,alerts[0].dose_id)
            self.assertEqual(dose.status,'pending')
    async def test_circle_and_role_permissions_and_idempotent_attention(self):
        await self.scan();ident=(await self.alerts())[0].id
        for role in ('family','caregiver','doctor'):
            response=await self.client.get(self.path+'/dose-alerts',headers=self.headers(role))
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.headers['cache-control'],'private, no-store')
        for role in ('elder','outsider'):
            self.assertEqual((await self.client.get(self.path+'/dose-alerts',headers=self.headers(role))).status_code,403)
            self.assertEqual((await self.client.post(self.path+f'/dose-alerts/{ident}/attend',headers=self.headers(role))).status_code,403)
        other=uuid4()
        async with self.sessions() as db:
            db.add(Patient(id=other,full_name='Other synthetic circle',birth_date=self.patient.birth_date,conditions=[]))
            await db.flush()
            db.add(PatientMember(patient_id=other,user_id=self.users['family'].id,role=RoleType.FAMILY))
            await db.commit()
        crossed=await self.client.post(f'/api/v1/patients/{other}/dose-alerts/{ident}/attend',headers=self.headers('family'))
        self.assertEqual(crossed.status_code,404)
        first=await self.client.post(self.path+f'/dose-alerts/{ident}/attend',headers=self.headers('doctor'))
        second=await self.client.post(self.path+f'/dose-alerts/{ident}/attend',headers=self.headers('caregiver'))
        self.assertEqual(first.status_code,200)
        self.assertEqual(second.json(),first.json())
        self.assertEqual(second.json()['dose_status'],'pending')
    async def test_confirmed_cancelled_and_archived_doses_do_not_alert(self):
        for status in ('taken','omitted','cancelled'):
            async with self.sessions() as db:
                dose=await db.scalar(select(ScheduledDose).order_by(ScheduledDose.scheduled_at))
                dose.status=status;await db.commit()
            self.assertEqual(await self.scan(),0)
        async with self.sessions() as db:
            dose=await db.scalar(select(ScheduledDose).order_by(ScheduledDose.scheduled_at));dose.status='pending'
            patient=await db.get(Patient,self.patient.id);patient.archived_at=self.now
            await db.commit()
        self.assertEqual(await self.scan(),0)
    async def test_doses_older_than_max_age_never_alert_or_push(self):
        # Un servidor que estuvo apagado no debe alertar por dosis de hace días.
        async with self.sessions() as db:
            first=(await db.scalars(select(ScheduledDose).order_by(ScheduledDose.scheduled_at))).first().id
        late = self.now + timedelta(hours=24, minutes=1)
        created=await self.scan(late)
        alerted={a.dose_id for a in await self.alerts()}
        self.assertNotIn(first,alerted)
        self.assertEqual(len(alerted),created)
    async def test_old_dose_alerts_only_inside_window(self):
        async with self.sessions() as db:
            first=(await db.scalars(select(ScheduledDose).order_by(ScheduledDose.scheduled_at))).first().id
        self.assertEqual(await self.scan(self.now+timedelta(hours=23)),1)
        self.assertEqual({a.dose_id for a in await self.alerts()},{first})
    async def test_max_age_is_configurable(self):
        async with self.sessions() as db:
            first=(await db.scalars(select(ScheduledDose).order_by(ScheduledDose.scheduled_at))).first().id
        self.settings.dose_alert_max_age_hours=48
        await self.scan(self.now+timedelta(hours=30))
        self.assertIn(first,{a.dose_id for a in await self.alerts()})
    async def test_timezone_and_configured_tolerance(self):
        self.settings.dose_alert_tolerance_minutes=61
        self.assertEqual(await self.scan(),0)
        self.assertEqual(await self.scan((self.now+timedelta(minutes=1)).astimezone(SANTIAGO)),1)
        self.assertEqual(await self.scan(self.now+timedelta(minutes=1)),0)
        with self.assertRaises(ValueError):await self.scan(self.now.replace(tzinfo=None))
    async def test_dst_instant_uses_elapsed_utc_not_wall_clock(self):
        instant=datetime(2026,4,5,4,30,tzinfo=timezone.utc)
        async with self.sessions() as db:
            dose=await db.scalar(select(ScheduledDose).order_by(ScheduledDose.scheduled_at))
            dose.scheduled_at=instant-timedelta(minutes=60);await db.commit()
        self.assertEqual(await self.scan(instant.astimezone(SANTIAGO)),1)
        self.assertEqual(await self.scan(instant),0)
    async def test_push_failure_keeps_durable_alert_and_generic_inbox(self):
        self.push.side_effect=RuntimeError('synthetic transport failure')
        self.assertEqual(await self.scan(),1)
        self.assertEqual(len(await self.alerts()),1)
        from app.features.notifications import feed
        from app.features.fcm import BODIES
        for role in ('family','caregiver','doctor'):
            async with self.sessions() as db:items=await feed(db,self.users[role])
            rows=[r for r in items if r['view']=='dose_alerts']
            self.assertEqual(len(rows),1)
            self.assertNotIn('Medicamento',rows[0]['title'])
        async with self.sessions() as db:items=await feed(db,self.users['elder'])
        self.assertFalse(any(r['view']=='dose_alerts' for r in items))
        self.assertNotIn('Medicamento',BODIES['update'])
    async def test_database_uniqueness_and_revoked_membership(self):
        await self.scan();alert=(await self.alerts())[0]
        async with self.sessions() as db:
            db.add(DoseAlert(patient_id=self.patient.id,dose_id=alert.dose_id))
            with self.assertRaises(IntegrityError):await db.commit()
        async with self.sessions() as db:
            member=await db.scalar(select(PatientMember).where(PatientMember.patient_id==self.patient.id,PatientMember.user_id==self.users['doctor'].id))
            await db.delete(member);await db.commit()
        response=await self.client.get(self.path+'/dose-alerts',headers=self.headers('doctor'))
        self.assertEqual(response.status_code,403)

    async def test_slow_push_does_not_block_detection_and_same_circle_is_grouped(self):
        import asyncio
        from app.jobs.dose_alerts import detect_due, dispatch_pending
        self.assertEqual(await detect_due(sessions=self.sessions,now=self.now),1)
        started=asyncio.Event();release=asyncio.Event()
        async def slow(*args):started.set();await release.wait()
        task=asyncio.create_task(dispatch_pending(sessions=self.sessions,now=self.now,notify=slow))
        try:
            await asyncio.wait_for(started.wait(),1)
            async with self.sessions() as db:
                doses=list(await db.scalars(select(ScheduledDose).order_by(ScheduledDose.scheduled_at)))
                doses[1].scheduled_at=self.now-timedelta(minutes=61);await db.commit()
            self.assertEqual(await asyncio.wait_for(detect_due(sessions=self.sessions,now=self.now),1),1)
        finally:
            release.set();await task
        self.assertEqual(len(await self.alerts()),2)
        await dispatch_pending(sessions=self.sessions,now=self.now,notify=self.push)
        self.push.assert_awaited_once()
