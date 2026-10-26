"""Regresión de los casos del video con familias independientes y servicios simulados."""
import base64
from datetime import date, datetime, timedelta, timezone
import io
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import httpx
from PIL import Image
from sqlalchemy import JSON, event, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.main import app
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token, hash_password
from app.features.routine import SANTIAGO
from app.models.user import User
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.enums import RoleType
from app.models.shared_care import PhotoStorageLock, CareControl
from app.models.product import RefreshSession


class ProductWorkflowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password=hash_password('Synthetic123!')

    async def asyncSetUp(self):
        _hits.clear()
        self.engine=create_async_engine('sqlite+aiosqlite:///:memory:')
        @event.listens_for(self.engine.sync_engine,'connect')
        def foreign_keys(connection,_):
            cursor=connection.cursor();cursor.execute('PRAGMA foreign_keys=ON');cursor.close()
        self.original={key:Patient.__table__.c[key].type for key in ('conditions','extra')}
        for key in self.original:Patient.__table__.c[key].type=JSON()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions=async_sessionmaker(self.engine,expire_on_commit=False)
        async def db():
            async with self.sessions() as session:yield session
        app.dependency_overrides[get_db]=db
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver')
        self.users={}
        async with self.sessions() as session:
            for name,role in [('a','family'),('b','family'),('caregiver','caregiver'),('newcaregiver','caregiver'),('doctor','doctor'),('elder','elder'),('elder_b','elder')]:
                self.users[name]=User(id=uuid4(),full_name='Cuenta '+name,email=name+'@example.com',profile_role=RoleType(role),email_verified=True,password_hash=self.password)
                session.add(self.users[name])
            await session.flush()
            self.patients={}
            for owner in ('a','b'):
                row=Patient(id=uuid4(),full_name='Persona '+owner,birth_date=date(1950,1,1),conditions=[],notes='El próximo control era el 19-10-2020.')
                session.add(row);await session.flush();self.patients[owner]=row
                session.add(PatientMember(patient_id=row.id,user_id=self.users[owner].id,role=RoleType.FAMILY,is_owner=True))
            for name in ('caregiver','doctor','elder'):
                session.add(PatientMember(patient_id=self.patients['a'].id,user_id=self.users[name].id,role=self.users[name].profile_role,is_owner=False))
            session.add(PatientMember(patient_id=self.patients['b'].id,user_id=self.users['elder_b'].id,role=RoleType.ELDER,is_owner=False))
            session.add(PhotoStorageLock(id=1));await session.commit()
        self.path='/api/v1/patients/'+str(self.patients['a'].id)
        self.today=datetime.now(timezone.utc).astimezone(SANTIAGO).date()

    async def asyncTearDown(self):
        app.dependency_overrides.clear();_hits.clear()
        await self.client.aclose();await self.engine.dispose()
        for key,value in self.original.items():Patient.__table__.c[key].type=value

    def headers(self,name):
        return {'Authorization':'Bearer '+create_access_token(self.users[name].id)}

    async def activity(self,title='Pasear',clock='12:30'):
        response=await self.client.post(self.path+'/activities',headers=self.headers('a'),json={'client_id':str(uuid4()),'title':title,'activity_date':self.today.isoformat(),'activity_time':clock})
        self.assertEqual(response.status_code,201,response.text)
        return response.json()

    async def test_two_families_can_create_their_own_circle_and_cannot_read_each_other(self):
        for owner in ('a','b'):
            response=await self.client.post('/api/v1/patients',headers=self.headers(owner),json={'full_name':'Nueva ficha '+owner,'birth_date':'1950-01-01'})
            self.assertEqual(response.status_code,201)
            new_id=response.json()['patient_id']
            invitation=await self.client.post('/api/v1/patients/'+new_id+'/invitations',headers=self.headers(owner),json={'email':'newcaregiver@example.com','role':'caregiver'})
            self.assertEqual(invitation.status_code,201,invitation.text)
            self.assertIn('#invitacion=',invitation.json()['invitation_url'])
        private=await self.client.get(self.path,headers=self.headers('b'))
        self.assertEqual(private.status_code,403)
        listed=await self.client.get('/api/v1/patients',headers=self.headers('b'))
        self.assertTrue(all(r['patient_id']!=str(self.patients['a'].id) for r in listed.json()['items']))

    async def test_doctor_cannot_read_photos_or_change_routine_or_send_chat(self):
        activity=await self.activity()
        for route in ('/photos','/activities'):
            self.assertEqual((await self.client.get(self.path+route,headers=self.headers('doctor'))).status_code,403)
        result=await self.client.patch(self.path+'/activities/'+activity['activity_id']+'/status',headers=self.headers('doctor'),json={'status':'done','version':1})
        self.assertEqual(result.status_code,403)
        self.assertEqual((await self.client.post(self.path+'/messages',headers=self.headers('doctor'),json={'text':'No autorizado'})).status_code,403)
        self.assertEqual((await self.client.get(self.path+'/messages',headers=self.headers('doctor'))).status_code,200)

    async def test_three_activities_are_shared_with_elder_and_caregiver_and_keep_status(self):
        rows=[await self.activity('Actividad '+str(i),clock) for i,clock in enumerate(('09:00','12:30','14:00'))]
        for role in ('a','caregiver','elder'):
            response=await self.client.get(self.path+'/activities',headers=self.headers(role),params={'on':self.today.isoformat()})
            self.assertEqual(len(response.json()['items']),3)
            self.assertEqual([r['activity_time'] for r in response.json()['items']],['09:00','12:30','14:00'])
        await self.client.patch(self.path+'/activities/'+rows[0]['activity_id']+'/status',headers=self.headers('elder'),json={'status':'done','version':1})
        response=await self.client.get(self.path+'/activities',headers=self.headers('a'),params={'on':self.today.isoformat()})
        self.assertEqual(response.json()['items'][0]['status'],'done')

    async def test_invitation_delivery_reports_the_actual_result_and_binds_destination(self):
        delivery=AsyncMock(return_value='sent')
        with patch('app.features.circle_router.send_invitation',delivery):
            response=await self.client.post(self.path+'/invitations',headers=self.headers('a'),json={'email':'newcaregiver@example.com','role':'caregiver'})
        self.assertEqual(response.status_code,201,response.text)
        self.assertEqual(response.json()['delivery_status'],'sent')
        self.assertEqual(delivery.await_args.args[0],'newcaregiver@example.com')
        token=response.json()['token']
        self.assertEqual((await self.client.post('/api/v1/invitations/accept',headers=self.headers('b'),json={'token':token})).status_code,400)
        self.assertEqual((await self.client.post('/api/v1/invitations/accept',headers=self.headers('newcaregiver'),json={'token':token})).status_code,200)

    async def test_invitation_rejects_account_profile_mismatch(self):
        response=await self.client.post(self.path+'/invitations',headers=self.headers('a'),json={'email':'newcaregiver@example.com','role':'doctor'})
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.json()['error']['code'],'INVITATION_PROFILE_MISMATCH')

    async def test_elder_cannot_be_bound_to_another_person(self):
        other='/api/v1/patients/'+str(self.patients['b'].id)
        invitation=await self.client.post(other+'/invitations',headers=self.headers('b'),json={'email':'elder@example.com','role':'elder'})
        self.assertEqual(invitation.status_code,201)
        accepted=await self.client.post('/api/v1/invitations/accept',headers=self.headers('elder'),json={'token':invitation.json()['token']})
        self.assertEqual(accepted.status_code,409)
        self.assertEqual(accepted.json()['error']['code'],'ELDER_ALREADY_LINKED')

    async def test_account_name_is_editable_but_identity_role_and_other_users_are_not(self):
        response=await self.client.patch('/api/v1/users/me',headers=self.headers('a'),json={'full_name':'Nombre corregido'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['full_name'],'Nombre corregido')
        self.assertEqual((await self.client.patch('/api/v1/users/me',headers=self.headers('a'),json={'full_name':None})).status_code,422)
        self.assertEqual((await self.client.patch('/api/v1/users/me',headers=self.headers('a'),json={'full_name':'Nombre','profile_role':'doctor'})).status_code,422)
        other=await self.client.get('/api/v1/users/me',headers=self.headers('b'))
        self.assertEqual(other.json()['full_name'],'Cuenta b')

    async def test_assistant_equivalent_daily_questions_do_not_deny_existing_activities(self):
        await self.activity('Pasear','12:30');await self.activity('Salir','14:00')
        settings=SimpleNamespace(ai_enabled=True,nvidia_api_key='synthetic',ai_model='test')
        with patch('app.features.assistant_router.get_settings',return_value=settings),patch('app.features.assistant_router.generate_answer',new=AsyncMock()) as provider:
            for text in ('¿Qué tengo hoy de actividad?','¿Cuál es la rutina de hoy?','Actividades del '+self.today.isoformat()):
                response=await self.client.post(self.path+'/assistant/messages',headers=self.headers('a'),json={'text':text})
                self.assertEqual(response.status_code,200,response.text)
                self.assertIn('Pasear',response.json()['answer']);self.assertIn('Salir',response.json()['answer'])
                self.assertEqual(response.json()['answer_kind'],'records')
            provider.assert_not_awaited()

    async def test_assistant_does_not_call_old_notes_a_future_appointment(self):
        settings=SimpleNamespace(ai_enabled=True,nvidia_api_key='synthetic',ai_model='test')
        with patch('app.features.assistant_router.get_settings',return_value=settings):
            response=await self.client.post(self.path+'/assistant/messages',headers=self.headers('a'),json={'text':'¿Cuándo es el próximo control?'})
        self.assertIn('fechas pasadas',response.json()['answer'])
        self.assertIn('No hay un próximo control futuro',response.json()['answer'])

    async def test_assistant_picks_nearest_control_even_with_many_future_records(self):
        async with self.sessions() as session:
            for offset in range(1,26):
                session.add(CareControl(patient_id=self.patients['a'].id,author_id=self.users['a'].id,control_date=self.today+timedelta(days=offset),notes='Control '+str(offset)))
            await session.commit()
        settings=SimpleNamespace(ai_enabled=True,nvidia_api_key='synthetic',ai_model='test')
        with patch('app.features.assistant_router.get_settings',return_value=settings):
            response=await self.client.post(self.path+'/assistant/messages',headers=self.headers('a'),json={'text':'¿Cuál es el próximo control?'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertIn((self.today+timedelta(days=1)).isoformat(),response.json()['answer'])
        self.assertIn('Control 1',response.json()['answer'])

    async def test_assistant_rejects_invalid_and_out_of_range_dates(self):
        settings=SimpleNamespace(ai_enabled=True,nvidia_api_key='synthetic',ai_model='test')
        with patch('app.features.assistant_router.get_settings',return_value=settings):
            for value in ('31/02/2026','9999-12-31','1999-12-31'):
                response=await self.client.post(self.path+'/assistant/messages',headers=self.headers('a'),json={'text':'Mi rutina para '+value})
                self.assertEqual(response.status_code,422,response.text)

    async def test_refresh_is_single_use_and_reuse_revokes_the_new_access(self):
        login=await self.client.post('/api/v1/auth/login',json={'email':'a@example.com','password':'Synthetic123!'})
        self.assertEqual(login.status_code,200,login.text)
        self.assertIn('HttpOnly',login.headers['set-cookie'])
        original=login.json()['refresh_token']
        renewed=await self.client.post('/api/v1/auth/refresh',json={'refresh_token':original})
        self.assertEqual(renewed.status_code,200,renewed.text)
        self.assertNotEqual(renewed.json()['refresh_token'],original)
        headers={'Authorization':'Bearer '+renewed.json()['access_token']}
        self.assertEqual((await self.client.get('/api/v1/users/me',headers=headers)).status_code,200)
        reuse=await self.client.post('/api/v1/auth/refresh',json={'refresh_token':original})
        self.assertEqual(reuse.status_code,401)
        self.assertEqual((await self.client.get('/api/v1/users/me',headers=headers)).status_code,401)
        async with self.sessions() as db:
            rows=list(await db.scalars(select(RefreshSession)))
            self.assertTrue(all(r.revoked_at for r in rows));self.assertTrue(all(r.token_hash!=original for r in rows))

    async def test_cookie_refresh_binds_origin_and_logout_revokes_access(self):
        origin={'Origin':'https://agecare.example.org'}
        login=await self.client.post('/api/v1/auth/login',headers=origin,json={'email':'a@example.com','password':'Synthetic123!'})
        rejected=await self.client.post('/api/v1/auth/refresh',headers={'Origin':'https://other.example.org'},json={})
        self.assertEqual(rejected.status_code,403)
        renewed=await self.client.post('/api/v1/auth/refresh',headers=origin,json={})
        self.assertEqual(renewed.status_code,200,renewed.text)
        headers={'Authorization':'Bearer '+renewed.json()['access_token']}
        self.assertEqual((await self.client.post('/api/v1/auth/logout',headers=origin,json={})).status_code,204)
        self.assertEqual((await self.client.get('/api/v1/users/me',headers=headers)).status_code,401)

    def image(self):
        stream=io.BytesIO();Image.new('RGB',(20,20),'blue').save(stream,format='PNG')
        return {'media_type':'image/png','content_base64':base64.b64encode(stream.getvalue()).decode()}

    async def test_professional_document_is_private_and_never_self_verified(self):
        result=await self.client.put('/api/v1/marketplace/profile/assets/certificate',headers=self.headers('caregiver'),json=self.image())
        self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()['verification_status'],'not_verified')
        private=await self.client.get('/api/v1/marketplace/profile/assets/certificate',headers=self.headers('a'))
        self.assertEqual(private.status_code,403)
        shared=await self.client.get('/api/v1/marketplace/caregivers/'+str(self.users['caregiver'].id)+'/assets/certificate',headers=self.headers('a'))
        self.assertEqual(shared.status_code,404)
        own=await self.client.get('/api/v1/marketplace/profile/assets/certificate',headers=self.headers('caregiver'))
        self.assertEqual(own.status_code,200)

    async def test_avatar_rejects_fake_files_and_unauthorized_uploads(self):
        fake={'media_type':'image/png','content_base64':base64.b64encode(b'not an image').decode()}
        self.assertEqual((await self.client.put('/api/v1/marketplace/profile/assets/avatar',headers=self.headers('caregiver'),json=fake)).status_code,422)
        self.assertEqual((await self.client.put('/api/v1/marketplace/profile/assets/avatar',headers=self.headers('a'),json=self.image())).status_code,403)
        valid=await self.client.put('/api/v1/marketplace/profile/assets/avatar',headers=self.headers('caregiver'),json=self.image())
        self.assertEqual(valid.status_code,200)

    async def test_notification_feed_and_read_state_are_isolated_by_membership(self):
        await self.client.post(self.path+'/messages',headers=self.headers('caregiver'),json={'text':'Mensaje de prueba'})
        feed=await self.client.get('/api/v1/notifications',headers=self.headers('a'))
        self.assertEqual(feed.status_code,200,feed.text)
        self.assertEqual(len(feed.json()['items']),1)
        notice=feed.json()['items'][0]
        self.assertEqual(notice['patient_context']['patient_id'],str(self.patients['a'].id))
        outsider=await self.client.get('/api/v1/notifications',headers=self.headers('b'))
        self.assertEqual(outsider.json()['items'],[])
        self.assertEqual((await self.client.post('/api/v1/notifications/read',headers=self.headers('b'),json={'key':notice['key']})).status_code,404)
        self.assertEqual((await self.client.post('/api/v1/notifications/read',headers=self.headers('a'),json={'key':notice['key']})).status_code,200)
        updated=await self.client.get('/api/v1/notifications',headers=self.headers('a'))
        self.assertTrue(updated.json()['items'][0]['read'])

    async def test_push_rejects_ssrf_destinations_and_logout_removes_device(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
        from pydantic import SecretStr
        from app.models.product import PushSubscription
        public=ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(Encoding.X962,PublicFormat.UncompressedPoint)
        keys={'p256dh':base64.urlsafe_b64encode(public).decode().rstrip('='),'auth':base64.urlsafe_b64encode(b'0123456789abcdef').decode().rstrip('=')}
        login=await self.client.post('/api/v1/auth/login',json={'email':'a@example.com','password':'Synthetic123!'})
        token=login.json()['access_token'];headers={'Authorization':'Bearer '+token}
        settings=SimpleNamespace(push_enabled=True,push_private_key=SecretStr('synthetic-only'))
        with patch('app.features.push.get_settings',return_value=settings):
            for endpoint in ('http://127.0.0.1/x','https://localhost/x','https://fcm.googleapis.com.evil.test/x','https://fcm.googleapis.com:8080/x'):
                response=await self.client.post('/api/v1/notifications/push/subscriptions',headers=headers,json={'endpoint':endpoint,'keys':keys})
                self.assertEqual(response.status_code,422,response.text)
            valid=await self.client.post('/api/v1/notifications/push/subscriptions',headers=headers,json={'endpoint':'https://fcm.googleapis.com/fcm/send/synthetic','keys':keys})
            self.assertEqual(valid.status_code,200,valid.text)
        await self.client.post('/api/v1/auth/logout',json={'refresh_token':login.json()['refresh_token']})
        async with self.sessions() as db:
            self.assertEqual(list(await db.scalars(select(PushSubscription))),[])

    async def test_certificate_sharing_requires_explicit_consent_and_published_profile(self):
        from pypdf import PdfWriter,PdfReader
        writer=PdfWriter();writer.add_blank_page(width=300,height=300);stream=io.BytesIO();writer.write(stream)
        body={'media_type':'application/pdf','content_base64':base64.b64encode(stream.getvalue()).decode(),'share_with_families':True}
        saved=await self.client.put('/api/v1/marketplace/profile/assets/certificate',headers=self.headers('caregiver'),json=body)
        self.assertEqual(saved.status_code,200,saved.text)
        profile={'display_name':'Cuidadora de prueba','commune':'Santiago','introduction':'Experiencia ficticia para pruebas','services':'Acompañamiento','availability':'Mañanas','years_experience':2,'published':True,'version':0}
        self.assertEqual((await self.client.put('/api/v1/marketplace/profile',headers=self.headers('caregiver'),json=profile)).status_code,200)
        path='/api/v1/marketplace/caregivers/'+str(self.users['caregiver'].id)+'/assets/certificate'
        shared=await self.client.get(path,headers=self.headers('a'));self.assertEqual(shared.status_code,200,shared.text)
        self.assertEqual(shared.json()['verification_status'],'not_verified')
        self.assertEqual(len(PdfReader(io.BytesIO(base64.b64decode(shared.json()['content_base64']))).pages),1)
        self.assertEqual((await self.client.get(path,headers=self.headers('doctor'))).status_code,403)
        await self.client.put('/api/v1/marketplace/profile',headers=self.headers('caregiver'),json={**profile,'version':1,'published':False})
        self.assertEqual((await self.client.get(path,headers=self.headers('a'))).status_code,404)
