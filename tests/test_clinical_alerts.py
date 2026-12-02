import unittest
from datetime import datetime, timezone, timedelta
from uuid import UUID, uuid4
from unittest.mock import AsyncMock, patch
from sqlalchemy import select
from app.core.config import get_settings
from app.models.dose_alert import DoseAlert
from app.models.mobile_notices import HelpAlert
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.enums import RoleType
import test_vitals as shared


class ClinicalAlertTests(unittest.IsolatedAsyncioTestCase):
    password = 'synthetic-not-for-login'
    asyncSetUp = shared.VitalsTests.asyncSetUp
    asyncTearDown = shared.VitalsTests.asyncTearDown
    headers = shared.VitalsTests.headers
    batch = shared.VitalsTests.batch

    async def ingest(self, value=101, kind='heart_rate', **changes):
        body = self.batch()
        body['source'] = 'manual'
        body['readings'][0].update(value=value, type=kind, **changes)
        response = await self.client.post(self.path+'/vitals/batch', headers=self.headers('caregiver'), json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return body

    async def alerts(self):
        async with self.sessions() as db:
            return list(await db.scalars(select(DoseAlert)))

    async def test_manual_outside_range_once_and_timezone_alias(self):
        body = await self.ingest(measured_at='2026-11-05T12:00:00Z')
        response = await self.client.post(self.path+'/vitals/batch', headers=self.headers('caregiver'), json=body)
        self.assertEqual(response.json()['duplicates'], 1)
        body['readings'][0].update(client_id=str(uuid4()), measured_at='2026-11-05T09:00:00-03:00')
        response = await self.client.post(self.path+'/vitals/batch', headers=self.headers('caregiver'), json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['duplicates'],1)
        rows = await self.alerts()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].kind, 'vital')

    async def test_boundaries_and_steps_do_not_alert(self):
        with patch('app.jobs.dose_alerts.dispatch_pending',new=AsyncMock()) as dispatch:
            for value,kind in [(60,'heart_rate'),(100,'heart_rate'),(95,'spo2'),(100,'spo2'),(0,'steps')]:
                await self.ingest(value,kind)
            self.assertEqual(await self.alerts(),[])
            dispatch.assert_not_awaited()
            await self.ingest(94,'spo2')
            self.assertEqual(len(await self.alerts()),1)
            dispatch.assert_awaited_once()

    async def test_threshold_roles_validation_and_new_readings(self):
        defaults = dict(heart_min=60,heart_max=100,spo2_min=95,spo2_max=100)
        for role in ('family','caregiver','doctor'):
            r=await self.client.get(self.path+'/vital-thresholds',headers=self.headers(role))
            self.assertEqual(r.status_code,200,r.text)
        for role in ('family','elder','outsider'):
            r=await self.client.put(self.path+'/vital-thresholds',headers=self.headers(role),json=defaults)
            self.assertEqual(r.status_code,403)
        for role in ('caregiver','doctor'):
            r=await self.client.put(self.path+'/vital-thresholds',headers=self.headers(role),json=defaults|{'heart_max':120})
            self.assertEqual(r.status_code,200,r.text)
        await self.ingest(110)
        self.assertEqual(await self.alerts(),[])
        invalid=await self.client.put(self.path+'/vital-thresholds',headers=self.headers('doctor'),json=defaults|{'heart_min':150})
        self.assertEqual(invalid.status_code,422)

    async def test_alert_permissions_and_generic_notice(self):
        await self.ingest()
        alert=(await self.alerts())[0]
        for role in ('elder','outsider'):
            self.assertEqual((await self.client.get(self.path+'/dose-alerts',headers=self.headers(role))).status_code,403)
            self.assertEqual((await self.client.post(self.path+f'/dose-alerts/{alert.id}/attend',headers=self.headers(role))).status_code,403)
        r=await self.client.post(self.path+f'/dose-alerts/{alert.id}/attend',headers=self.headers('doctor'))
        self.assertEqual(r.status_code,200,r.text)

        from app.features.notifications import feed
        await self.ingest(120)
        async with self.sessions() as db: notices=await feed(db,self.users['family'])
        titles=[x['title'] for x in notices if x['key'].startswith('dose:')]
        self.assertEqual(titles,['Hay una alerta de cuidado para revisar'])

    async def test_simulator_and_feature_disabled(self):
        with patch.dict('os.environ',{'WEARABLE_SIMULATOR_ENABLED':'true'}):
            body=self.batch();body['readings'][0]['value']=150
            self.assertEqual((await self.client.post(self.path+'/vitals/batch',headers=self.headers('family'),json=body)).status_code,200)
        self.assertEqual((await self.alerts())[0].source,'simulator')
        with patch('app.features.clinical_alerts.get_settings',return_value=get_settings().model_copy(update={'clinical_alerts_enabled':False})):
            await self.ingest(130)
        self.assertEqual(len(await self.alerts()),1)

    async def test_fall_reuses_help_and_attending_either_flow_syncs(self):
        body=dict(client_id=str(uuid4()),source='wearable',measured_at=datetime.now(timezone.utc).isoformat())
        with patch.dict('os.environ',{'WEARABLE_SIMULATOR_ENABLED':'true'}),patch('app.features.clinical_alerts.deliver_fall',new=AsyncMock()) as send:
            first=await self.client.post(self.path+'/fall-events',headers=self.headers('caregiver'),json=body)
            again=await self.client.post(self.path+'/fall-events',headers=self.headers('doctor'),json=body)
            self.assertEqual(first.status_code,201,first.text)
            self.assertEqual(first.json(),again.json());send.assert_awaited_once()
            self.assertTrue(first.json()['simulation'])
            help_id=first.json()['help_id']
            r=await self.client.get('/api/v1/help-alerts/'+help_id,headers=self.headers('doctor'))
            self.assertEqual(r.status_code,200,r.text);self.assertTrue(r.json()['simulation'])
            r=await self.client.post('/api/v1/help-alerts/'+help_id+'/attend',headers=self.headers('doctor'))
            self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['state'],'attended')
            async with self.sessions() as db:
                alert=await db.get(DoseAlert,UUID(first.json()['id']))
                self.assertEqual(alert.attended_by,self.users['doctor'].id)
            altered=body|{'source':'simulator'}
            self.assertEqual((await self.client.post(self.path+'/fall-events',headers=self.headers('family'),json=altered)).status_code,409)

    async def test_cross_circle_and_fall_auth_disable_and_expired_review(self):
        body=dict(client_id=str(uuid4()),source='simulator',measured_at=datetime.now(timezone.utc).isoformat())
        for role in ('elder','outsider'):
            self.assertEqual((await self.client.post(self.path+'/fall-events',headers=self.headers(role),json=body)).status_code,403)
        with patch.dict('os.environ',{'WEARABLE_SIMULATOR_ENABLED':'false'}):
            self.assertEqual((await self.client.post(self.path+'/fall-events',headers=self.headers('caregiver'),json=body)).status_code,409)
        with patch.dict('os.environ',{'WEARABLE_SIMULATOR_ENABLED':'true'}),patch('app.features.clinical_alerts.deliver_fall',new=AsyncMock()):
            first=await self.client.post(self.path+'/fall-events',headers=self.headers('family'),json=body)
        async with self.sessions() as db:
            other=Patient(id=uuid4(),full_name='Other fixture',birth_date=self.patient.birth_date,conditions=[])
            db.add(other);await db.flush()
            db.add(PatientMember(patient_id=other.id,user_id=self.users['doctor'].id,role=RoleType.DOCTOR))
            row=await db.get(HelpAlert,UUID(first.json()['help_id']))
            row.created_at=datetime.now(timezone.utc)-timedelta(hours=1);await db.commit()
        path=f'/api/v1/patients/{other.id}/dose-alerts/{first.json()["id"]}/attend'
        self.assertEqual((await self.client.post(path,headers=self.headers('doctor'))).status_code,404)
        r=await self.client.post(self.path+f'/dose-alerts/{first.json()["id"]}/attend',headers=self.headers('doctor'))
        self.assertEqual(r.status_code,200,r.text)


class SimulatedNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_simulated_help_uses_existing_critical_channel_and_marks_simulation(self):
        import json
        import httpx
        from app.features.fcm import FcmSender, HELP_CHANNEL
        payloads=[]
        def receive(request):
            payloads.append(json.loads(request.content)['message'])
            return httpx.Response(200,json={})
        sender=FcmSender('synthetic-qa','fixture@example.invalid',None)
        with patch.object(sender,'_access',new=AsyncMock(return_value='synthetic')):
            async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
                self.assertEqual(await sender.send(client,'synthetic','help',{'simulation':'true'}),'accepted')
        self.assertIn('SIMULACI',payloads[0]['notification']['body'])
        self.assertEqual(payloads[0]['android']['notification']['channel_id'],HELP_CHANNEL)
        self.assertNotIn('heart_rate',str(payloads))
