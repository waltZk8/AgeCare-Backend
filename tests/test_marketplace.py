import unittest
from uuid import uuid4
import httpx
from sqlalchemy import JSON, event, select, func
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.main import app
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import hash_password, create_access_token
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.user import User
from app.models.enums import RoleType
from app.models.marketplace import InquiryMessage


class MarketplaceTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = hash_password('Synthetic123!')

    async def asyncSetUp(self):
        _hits.clear()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        @event.listens_for(self.engine.sync_engine, 'connect')
        def foreign_keys(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')
        self.original = {key: Patient.__table__.c[key].type for key in ('conditions','extra')}
        for key in self.original:
            Patient.__table__.c[key].type = JSON()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async def database():
            async with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = database
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver')
        self.users = {}
        async with self.sessions() as db:
            for key, role in [('family','family'),('family2','family'),('caregiver','caregiver'),('caregiver2','caregiver'),('doctor','doctor'),('elder','elder'),('pending','caregiver')]:
                user = User(id=uuid4(),full_name='Cuenta ficticia '+key,email=key+'@example.com',password_hash=self.password,profile_role=RoleType(role),email_verified=key!='pending')
                self.users[key] = user
                db.add(user)
            await db.commit()
        self.path = '/api/v1/marketplace'
        self.profile = dict(display_name='Cuidadora ficticia',commune='Santiago',introduction='Acompañamiento de prueba.',services='Compañía y paseos',availability='Lunes por la mañana',years_experience=3,published=True,version=0)

    async def asyncTearDown(self):
        app.dependency_overrides.clear()
        _hits.clear()
        await self.client.aclose()
        await self.engine.dispose()
        for key, value in self.original.items():
            Patient.__table__.c[key].type = value

    def headers(self, key):
        return {'Authorization':'Bearer '+create_access_token(self.users[key].id)}

    async def request(self, method, route, role='family', **kwargs):
        return await self.client.request(method,self.path+route,headers=self.headers(role),**kwargs)

    async def begin(self):
        response = await self.request('PUT','/profile','caregiver',json=self.profile)
        self.assertEqual(response.status_code,200,response.text)
        response = await self.request('POST','/inquiries',json={'caregiver_id':str(self.users['caregiver'].id),'text':'Consulta ficticia','client_id':str(uuid4())})
        self.assertEqual(response.status_code,201,response.text)
        return response.json()['inquiry_id']

    async def test_roundtrip_response_accept_persists_without_membership(self):
        iid = await self.begin()
        response = await self.request('POST',f'/inquiries/{iid}/messages','caregiver',json={'text':'Sí, tengo disponibilidad ficticia','client_id':str(uuid4())})
        self.assertEqual(response.status_code,200,response.text)
        history = (await self.request('GET',f'/inquiries/{iid}/messages')).json()
        self.assertEqual(history['status'],'responded')
        self.assertTrue(history['can_accept'])
        self.assertEqual(len(history['items']),2)
        accepted = await self.request('PATCH',f'/inquiries/{iid}',json={'status':'accepted','version':history['version']})
        self.assertEqual(accepted.json()['status'],'accepted')
        self.assertEqual((await self.request('GET','/inquiries','caregiver')).json()['items'][0]['status'],'accepted')
        self.assertEqual((await self.request('POST',f'/inquiries/{iid}/messages',json={'text':'Cerrada','client_id':str(uuid4())})).status_code,409)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(PatientMember)),0)

    async def test_idor_and_role_boundaries(self):
        iid = await self.begin()
        for role in ('family2','caregiver2'):
            self.assertEqual((await self.request('GET',f'/inquiries/{iid}/messages',role)).status_code,404)
            self.assertEqual((await self.request('POST',f'/inquiries/{iid}/messages',role,json={'text':'No autorizado','client_id':str(uuid4())})).status_code,404)
            self.assertEqual((await self.request('PATCH',f'/inquiries/{iid}',role,json={'status':'discarded','version':1})).status_code,404)
            self.assertEqual((await self.request('GET','/inquiries',role)).json()['items'],[])
        for role in ('elder','doctor'):
            self.assertEqual((await self.request('GET','/inquiries',role)).status_code,403)
        self.assertEqual((await self.request('PUT','/profile',json=self.profile)).status_code,403)
        self.assertEqual((await self.client.get(self.path+'/caregivers')).status_code,401)

    async def test_publication_confirmation_withdrawal_and_privacy(self):
        self.assertEqual((await self.request('PUT','/profile','pending',json=self.profile)).status_code,403)
        self.assertEqual((await self.request('PUT','/profile','pending',json={**self.profile,'published':False})).status_code,200)
        iid = await self.begin()
        catalog = await self.request('GET','/caregivers?q=Santiago')
        self.assertEqual(catalog.headers['cache-control'],'private, no-store')
        item = catalog.json()['items'][0]
        self.assertNotIn('email',item)
        self.assertNotIn('phone',item)
        self.assertNotIn('published',item)
        self.assertEqual((await self.request('GET','/caregivers?q=%25')).json()['items'],[])
        hidden = await self.request('PUT','/profile','caregiver',json={**self.profile,'published':False,'version':1})
        self.assertEqual(hidden.status_code,200)
        self.assertEqual((await self.request('GET','/caregivers')).json()['items'],[])
        self.assertEqual((await self.request('GET',f'/inquiries/{iid}/messages')).status_code,200)
        self.assertEqual((await self.request('POST','/inquiries','family2',json={'caregiver_id':str(self.users['caregiver'].id),'text':'Oculta','client_id':str(uuid4())})).status_code,404)

    async def test_duplicate_requests_and_message_retries_are_idempotent(self):
        iid = await self.begin()
        again = await self.request('POST','/inquiries',json={'caregiver_id':str(self.users['caregiver'].id),'text':'No duplicar','client_id':str(uuid4())})
        self.assertEqual(again.status_code,200)
        self.assertTrue(again.json()['existing'])
        self.assertEqual(again.json()['inquiry_id'],iid)
        payload = {'text':'Una respuesta','client_id':str(uuid4())}
        first = await self.request('POST',f'/inquiries/{iid}/messages','caregiver',json=payload)
        replay = await self.request('POST',f'/inquiries/{iid}/messages','caregiver',json=payload)
        self.assertEqual(first.json()['message_id'],replay.json()['message_id'])
        wrong = await self.request('POST',f'/inquiries/{iid}/messages','caregiver',json={**payload,'text':'Otro texto'})
        self.assertEqual(wrong.status_code,409)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(InquiryMessage)),3)
            texts=list(await db.scalars(select(InquiryMessage.text)))
            self.assertEqual(texts.count('No duplicar'),1)

    async def test_stale_version_invalid_transition_and_discard(self):
        iid = await self.begin()
        self.assertEqual((await self.request('PATCH',f'/inquiries/{iid}',json={'status':'accepted','version':1})).status_code,409)
        await self.request('POST',f'/inquiries/{iid}/messages','caregiver',json={'text':'Respuesta','client_id':str(uuid4())})
        self.assertEqual((await self.request('PATCH',f'/inquiries/{iid}',json={'status':'accepted','version':1})).status_code,409)
        self.assertEqual((await self.request('PATCH',f'/inquiries/{iid}','caregiver',json={'status':'accepted','version':2})).status_code,409)
        result = await self.request('PATCH',f'/inquiries/{iid}','caregiver',json={'status':'discarded','version':2})
        self.assertEqual(result.json()['status'],'discarded')
        self.assertEqual((await self.request('PATCH',f'/inquiries/{iid}',json={'status':'accepted','version':3})).status_code,409)

    async def test_validation_and_profile_lost_update(self):
        await self.begin()
        self.assertEqual((await self.request('PUT','/profile','caregiver',json=self.profile)).status_code,409)
        for invalid in ({'years_experience':-1},{'introduction':' '},{'patient_id':str(uuid4())}):
            result = await self.request('PUT','/profile','caregiver',json={**self.profile,'version':1,**invalid})
            self.assertEqual(result.status_code,422)
