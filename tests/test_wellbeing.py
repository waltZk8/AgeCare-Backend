import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from unittest.mock import patch
from sqlalchemy import text
from app.features.wellbeing import evaluate
from app.models.circle import CircleMessage
from app.models.care_note import CareNote
from app.models.dose_alert import DoseAlert
from app.models.enums import RoleType
from app.models.medication import Medication, ScheduledDose
from app.models.vital import VitalReading
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.moderation import ModerationRemoval
import test_vitals as shared
import test_fg_migrations as migrations


class RuleTests(unittest.TestCase):
    def test_each_rule_and_precedence(self):
        cases = [
            ((0,0,0,0,'bien'),'green'), ((0,0,0,0,None),'yellow'),
            ((0,0,0,0,'regular'),'yellow'), ((0,0,0,0,'mal'),'red'),
            ((1,0,0,0,'bien'),'yellow'), ((0,1,0,0,'bien'),'yellow'),
            ((0,0,1,0,'bien'),'red'), ((0,0,0,1,'bien'),'yellow'),
            ((1,1,0,1,'bien'),'yellow'), ((1,1,1,1,'bien'),'red'),
            ((1,0,0,0,'mal'),'red'), ((0,1,0,1,'mal'),'red'),
            ((0,0,1,0,None),'red'), ((0,0,1,0,'regular'),'red'),
        ]
        for inputs, expected in cases:
            with self.subTest(inputs=inputs):
                state,why=evaluate(*inputs)
                self.assertEqual(state,expected);self.assertTrue(why)



class WellbeingTests(unittest.IsolatedAsyncioTestCase):
    password='synthetic-not-for-login'
    asyncTearDown=shared.VitalsTests.asyncTearDown
    headers=shared.VitalsTests.headers
    async def asyncSetUp(self):
        await shared.VitalsTests.asyncSetUp(self)
        self.now=datetime(2026,11,5,15,tzinfo=timezone.utc)
        self.enterContext(patch('app.features.wellbeing.now_utc',return_value=self.now))
        async with self.engine.begin() as c:
            await c.execute(text(migrations.migration('20261210_daily_wellbeing.py').VIEW_SQL))
    async def get(self,role='family',path=None):
        return await self.client.get((path or self.path)+'/wellbeing',headers=self.headers(role))
    async def mood(self,value,at=None,role='elder'):
        row=CircleMessage(patient_id=self.patient.id,author_id=self.users[role].id,author_role=RoleType(role),
                          text=f'Hoy me siento {value}.',created_at=at or self.now)
        async with self.sessions() as db:db.add(row);await db.commit()
        return row
    async def test_missing_checkin_is_yellow_then_latest_checkin_controls(self):
        self.assertEqual((await self.get()).json()['state'],'yellow')
        await self.mood('bien');r=await self.get()
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['state'],'green')
        self.assertEqual(r.headers['cache-control'],'private, no-store')
        await self.mood('mal',self.now+timedelta(seconds=1))
        self.assertEqual((await self.get()).json()['state'],'red')
    async def test_day_is_santiago_not_utc_and_spoof_is_ignored(self):
        self.now=datetime(2026,11,5,2,30,tzinfo=timezone.utc)
        self.enterContext(patch('app.features.wellbeing.now_utc',return_value=self.now))
        await self.mood('bien',datetime(2026,11,5,1,tzinfo=timezone.utc))
        self.assertEqual((await self.get()).json()['date'],'2026-11-04')
        self.assertEqual((await self.get()).json()['state'],'green')
        await self.mood('mal',self.now,role='family')
        self.assertEqual((await self.get()).json()['state'],'green')
    async def test_moderated_checkin_is_excluded(self):
        row=await self.mood('bien')
        async with self.sessions() as db:
            db.add(ModerationRemoval(item_type='chat_message',item_id=row.id,moderation_item_id=uuid4(),decided_at=self.now));await db.commit()
        self.assertEqual((await self.get()).json()['state'],'yellow')
    async def test_incidents_today_and_open_fall_carry_over(self):
        await self.mood('bien')
        async with self.sessions() as db:
            db.add(CareNote(patient_id=self.patient.id,author_id=self.users['caregiver'].id,client_id=uuid4(),request_hash='fixture',
                kind='incident',incident_type='Fixture',body='Synthetic',occurred_at=self.now))
            await db.commit()
        self.assertEqual((await self.get()).json()['state'],'yellow')
        async with self.sessions() as db:
            db.add(DoseAlert(patient_id=self.patient.id,kind='fall',event_client_id=uuid4(),event_at=self.now-timedelta(days=2),detected_at=self.now-timedelta(days=2)))
            await db.commit()
        self.assertEqual((await self.get()).json()['state'],'red')
    async def test_dose_and_vital_counts_disappear_only_on_attention(self):
        await self.mood('bien')
        async with self.sessions() as db:
            plan=Medication(patient_id=self.patient.id,author_id=self.users['caregiver'].id,client_id=uuid4(),request_hash='fixture',
                name='Fixture',dose='Fixture',times=['08:00'],days_of_week=[0],start_date=self.now.date())
            db.add(plan);await db.flush()
            dose=ScheduledDose(patient_id=self.patient.id,medication_id=plan.id,plan_version=1,name='Fixture',dose='Fixture',instructions='',scheduled_at=self.now)
            vital=VitalReading(patient_id=self.patient.id,author_id=self.users['caregiver'].id,client_id=uuid4(),type='heart_rate',value=120,unit='bpm',source='manual',measured_at=self.now)
            db.add_all([dose,vital]);await db.flush()
            alerts=[DoseAlert(patient_id=self.patient.id,dose_id=dose.id),DoseAlert(patient_id=self.patient.id,kind='vital',vital_id=vital.id)]
            db.add_all(alerts);await db.commit()
        result=(await self.get()).json()
        self.assertEqual(result['state'],'yellow');self.assertEqual(result['inputs']['open_dose_alerts'],1)
        self.assertEqual(result['inputs']['open_vital_alerts'],1)
        for row in alerts:
            r=await self.client.post(self.path+f'/dose-alerts/{row.id}/attend',headers=self.headers('caregiver'))
            self.assertEqual(r.status_code,200,r.text)
        self.assertEqual((await self.get()).json()['state'],'green')
    async def test_two_real_circles_keep_independent_results(self):
        await self.mood('bien')
        async with self.sessions() as db:
            other=Patient(id=uuid4(),full_name='Other fixture',birth_date=self.patient.birth_date,conditions=[])
            db.add(other);await db.flush()
            db.add(PatientMember(patient_id=other.id,user_id=self.users['outsider'].id,role=RoleType.FAMILY))
            db.add(CircleMessage(patient_id=other.id,author_id=self.users['elder'].id,author_role=RoleType.ELDER,text='Hoy me siento mal.',created_at=self.now))
            await db.commit()
        foreign='/api/v1/patients/'+str(other.id)
        self.assertEqual((await self.get()).json()['state'],'green')
        self.assertEqual((await self.get(path=foreign)).status_code,403)
        self.assertEqual((await self.get('outsider',path=foreign)).json()['state'],'red')
    async def test_roles_and_cross_circle_do_not_reveal_indicator(self):
        for role in ('family','caregiver','doctor'):
            self.assertEqual((await self.get(role)).status_code,200)
        for role in ('outsider','elder'):
            self.assertEqual((await self.get(role)).status_code,403)
        self.assertEqual((await self.get(path='/api/v1/patients/'+str(uuid4()))).status_code,403)
