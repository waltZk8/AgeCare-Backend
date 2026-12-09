import base64
import unittest
from datetime import date
from uuid import uuid4
from unittest.mock import AsyncMock,patch
from sqlalchemy import select,func
import test_shared_care as shared
from app.features.caregiver_plan import FEATURES,set_caregiver_plan,publish_offer,OfferInput
from app.models.marketplace import CaregiverListing
from app.models.subscription import Subscription
from app.models.shared_care import CareControl
from app.models.patient_member import PatientMember

class PlanTests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(shared.SharedCareTests.setUpClass.__func__)
    asyncTearDown=shared.SharedCareTests.asyncTearDown
    headers=shared.SharedCareTests.headers
    async def asyncSetUp(self):
        await shared.SharedCareTests.asyncSetUp(self)
        for module in ('shared_care','circle_router','chat_attachments'):
            p=patch(f'app.features.{module}.notify_members',new=AsyncMock());p.start();self.addCleanup(p.stop)
        async with self.sessions() as db:
            db.add(CaregiverListing(user_id=self.users['caregiver'].id,display_name='QA',commune='Comuna QA',introduction='Perfil QA',services='Apoyo',availability='Dia',years_experience=1,published=True,version=1));await db.commit()
    async def request(self,path='',method='GET',role='caregiver',data=None):
        return await self.client.request(method,'/api/v1/caregiver-plan'+path,headers=self.headers(role),json=data)
    async def grant(self,enabled=True):
        async with self.sessions() as db: await set_caregiver_plan(db,self.users['caregiver'].id,enabled);await db.commit()
    async def upload(self,category='general'):
        return await self.client.post(self.path+'/photos',headers=self.headers('caregiver'),json={'caption':'Prueba','category':category,'image_base64':base64.b64encode(shared.picture()).decode()})
    async def test_plan_pro_cli_service(self):
        from scripts.plan_pro import change_plan
        email = self.users['caregiver'].email
        async with self.sessions() as db:
            self.assertFalse(await change_plan(db, email, 'ver'))
            self.assertTrue(await change_plan(db, email, 'activar'))
            self.assertTrue(await change_plan(db, email, 'activar'))
            self.assertTrue(await change_plan(db, email, 'ver'))
            self.assertFalse(await change_plan(db, email, 'desactivar'))
            self.assertFalse(await change_plan(db, email, 'ver'))
            with self.assertRaisesRegex(ValueError, 'no es de perfil Cuidadora'):
                await change_plan(db, self.users['family'].email, 'activar')
            with self.assertRaisesRegex(ValueError, 'No existe'):
                await change_plan(db, 'inexistente@example.invalid', 'ver')
            self.assertEqual(await db.scalar(select(func.count()).select_from(Subscription)), 2)

    async def test_free_gates_daily_care_and_no_public_activation(self):
        state=await self.request();self.assertEqual(state.json()['plan'],'free');self.assertEqual(set(state.json()['features']),set(FEATURES));self.assertFalse(any(state.json()['features'].values()))
        for path in ('/offers','/history','/report'):
            r=await self.request(path);self.assertEqual(r.status_code,402,r.text);self.assertIn('PREMIUM_REQUIRED',r.text);self.assertIn('plan Pro',r.json()['error']['message'])
        self.assertEqual((await self.request('/featured','PUT',data={'enabled':True})).status_code,402)
        self.assertEqual((await self.upload()).status_code,403)
        self.assertEqual((await self.upload('clinical')).status_code,403)
        record=await self.client.post(self.path+'/controls',headers=self.headers('caregiver'),json={'control_date':'2026-12-02','notes':'Registro gratuito'});self.assertEqual(record.status_code,201,record.text)
        chat=await self.client.post(self.path+'/messages',headers=self.headers('caregiver'),json={'text':'Texto gratuito','client_id':str(uuid4())});self.assertEqual(chat.status_code,201,chat.text)
        self.assertIn((await self.request('','POST',data={'plan':'premium'})).status_code,(404,405))
    async def test_plan_role_and_idempotent_service_preserves_charge_fields(self):
        for role in ('family','doctor','elder','outsider'):
            self.assertEqual((await self.request(role=role)).status_code,403)
        await self.grant();await self.grant()
        async with self.sessions() as db:
            rows=list(await db.scalars(select(Subscription)));self.assertEqual(len(rows),1);self.assertIsNone(rows[0].last_charge_status);self.assertIsNone(rows[0].last_charge_at)
            with self.assertRaises(Exception):await set_caregiver_plan(db,self.users['family'].id,True)
        await self.grant(False)
        self.assertEqual((await self.request()).json()['plan'],'free')
        async with self.sessions() as db:self.assertEqual(await db.scalar(select(func.count()).select_from(Subscription)),2)
    async def test_premium_offers_featured_and_downgrade(self):
        await self.grant()
        async with self.sessions() as db:await publish_offer(db,OfferInput(title='Oferta ficticia',description='Solo QA',contact='Contacto ficticio'));await db.commit()
        self.assertEqual(len((await self.request('/offers')).json()['items']),1)
        self.assertEqual((await self.upload()).status_code,403)
        self.assertEqual((await self.upload('clinical')).status_code,403)
        r=await self.request('/featured','PUT',data={'enabled':True});self.assertEqual(r.status_code,200,r.text)
        catalog=await self.client.get('/api/v1/marketplace/caregivers',headers=self.headers('family'));self.assertTrue(catalog.json()['items'][0]['featured'])
        await self.grant(False)
        catalog=await self.client.get('/api/v1/marketplace/caregivers',headers=self.headers('family'));self.assertFalse(catalog.json()['items'][0]['featured'])
        self.assertEqual((await self.request('/offers')).status_code,402)
    async def test_extended_history_scope_and_report(self):
        await self.grant()
        async with self.sessions() as db:
            db.add_all([CareControl(patient_id=self.patient.id,author_id=self.users['caregiver'].id,control_date=date(2026,1,1),notes='Propio'),CareControl(patient_id=self.patient.id,author_id=self.users['family'].id,control_date=date(2026,1,1),notes='Ajeno')]);await db.commit()
        r=await self.request('/history');self.assertEqual(r.status_code,200,r.text);self.assertEqual(len(r.json()['items']),1);self.assertEqual(r.json()['items'][0]['text'],'Propio')
        self.assertIn('control,1',(await self.request('/report')).json()['csv'])
        async with self.sessions() as db:
            member=await db.scalar(select(PatientMember).where(PatientMember.patient_id==self.patient.id,PatientMember.user_id==self.users['caregiver'].id));member.role=shared.RoleType.FAMILY;await db.commit()
        self.assertEqual((await self.request('/history')).json()['items'],[])
    async def test_chat_image_is_forbidden_with_pro_and_audio_stays_available(self):
        import io,wave
        payload={'kind':'image','client_id':str(uuid4()),'media_type':'image/png','content_base64':base64.b64encode(shared.picture()).decode()}
        path=self.path+'/messages/attachments'
        r=await self.client.post(path,headers=self.headers('caregiver'),json=payload);self.assertEqual(r.status_code,403,r.text)
        await self.grant()
        r=await self.client.post(path,headers=self.headers('caregiver'),json=payload);self.assertEqual(r.status_code,403,r.text)
        await self.grant(False)
        output=io.BytesIO()
        with wave.open(output,'wb') as w:w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000);w.writeframes(b'\x00\x00'*16000)
        payload.update(kind='audio',client_id=str(uuid4()),media_type='audio/wav',content_base64=base64.b64encode(output.getvalue()).decode())
        r=await self.client.post(path,headers=self.headers('caregiver'),json=payload);self.assertEqual(r.status_code,201,r.text)
