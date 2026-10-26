import unittest
from datetime import date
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
from app.models.shared_care import PhotoStorageLock
from app.models.routine import RoutineActivity

class RoutineTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = hash_password('Synthetic123!')

    async def asyncSetUp(self):
        _hits.clear()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        @event.listens_for(self.engine.sync_engine, 'connect')
        def foreign_keys(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')
        self.original = {key: Patient.__table__.c[key].type for key in ['conditions', 'extra']}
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
        async with self.sessions() as db:
            self.users = {}
            for role in ['family', 'caregiver', 'doctor', 'elder', 'outsider']:
                user = User(id=uuid4(), full_name='Cuenta ficticia '+role, email=role+'@example.com', password_hash=self.password,
                            profile_role=RoleType.FAMILY if role=='outsider' else RoleType(role), email_verified=True)
                self.users[role] = user
                db.add(user)
            self.patient = Patient(id=uuid4(), full_name='Persona ficticia', birth_date=date(1950,1,1), conditions=[])
            db.add(self.patient)
            db.add(PhotoStorageLock(id=1))
            await db.flush()
            for role, user in self.users.items():
                if role != 'outsider':
                    db.add(PatientMember(patient_id=self.patient.id, user_id=user.id, role=RoleType(role), is_owner=role=='family'))
            await db.commit()
        self.path = f'/api/v1/patients/{self.patient.id}'

    async def asyncTearDown(self):
        app.dependency_overrides.clear()
        _hits.clear()
        await self.client.aclose()
        await self.engine.dispose()
        for key, value in self.original.items():
            Patient.__table__.c[key].type = value

    def headers(self, role):
        return {'Authorization': 'Bearer '+create_access_token(self.users[role].id)}

    async def create(self, role='family', **changes):
        payload={'title':'Paseo ficticio','notes':'Con acompañamiento','activity_date':'2026-10-20','activity_time':'10:30','client_id':str(uuid4()),**changes}
        return await self.client.post(self.path+'/activities',headers=self.headers(role),json=payload)

    async def test_shared_crud_and_optimistic_versions(self):
        created=await self.create()
        self.assertEqual(created.status_code,201,created.text)
        item=created.json();url=self.path+'/activities/'+item['activity_id']
        self.assertEqual(item['scheduled_at'].replace('+00:00','Z'),'2026-10-20T13:30:00Z')
        for role in ('family','caregiver','elder'):
            response=await self.client.get(self.path+'/activities?on=2026-10-20',headers=self.headers(role))
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['items'][0]['title'],'Paseo ficticio')
            self.assertEqual(response.headers['cache-control'],'private, no-store')
        payload={'title':'Paseo editado','notes':'Otra nota','activity_date':'2026-10-21','activity_time':'11:00','version':1}
        self.assertEqual((await self.client.patch(url,headers=self.headers('doctor'),json=payload)).status_code,403)
        edited=await self.client.patch(url,headers=self.headers('caregiver'),json=payload)
        self.assertEqual(edited.json()['version'],2)
        self.assertEqual((await self.client.patch(url,headers=self.headers('family'),json=payload)).status_code,409)
        self.assertEqual((await self.client.get(self.path+'/activities?on=2026-10-20',headers=self.headers('family'))).json()['items'],[])
        self.assertEqual((await self.client.delete(url+'?version=1',headers=self.headers('family'))).status_code,409)
        self.assertEqual((await self.client.delete(url+'?version=2',headers=self.headers('caregiver'))).status_code,204)

    async def test_elder_completion_permissions_and_done_content_guard(self):
        item=(await self.create()).json();url=self.path+'/activities/'+item['activity_id']
        self.assertEqual((await self.create('elder')).status_code,403)
        payload={'title':'No permitido','activity_date':'2026-10-20','activity_time':'11:00','version':1}
        self.assertEqual((await self.client.patch(url,headers=self.headers('elder'),json=payload)).status_code,403)
        done=await self.client.patch(url+'/status',headers=self.headers('elder'),json={'status':'done','version':1})
        self.assertEqual(done.status_code,200,done.text)
        self.assertEqual(done.json()['status'],'done')
        self.assertIsNotNone(done.json()['completed_at'])
        self.assertEqual((await self.client.patch(url,headers=self.headers('family'),json={**payload,'version':2})).status_code,409)
        pending=await self.client.patch(url+'/status',headers=self.headers('elder'),json={'status':'pending','version':2})
        self.assertEqual(pending.json()['version'],3)
        await self.client.patch(url+'/status',headers=self.headers('caregiver'),json={'status':'done','version':3})
        denied=await self.client.patch(url+'/status',headers=self.headers('elder'),json={'status':'pending','version':4})
        self.assertEqual(denied.status_code,403)
        self.assertEqual((await self.client.delete(url+'?version=4',headers=self.headers('elder'))).status_code,403)

    async def test_outsider_and_cross_patient_cannot_read_or_write(self):
        item=(await self.create()).json();url=self.path+'/activities/'+item['activity_id']
        self.assertEqual((await self.client.get(self.path+'/activities',headers=self.headers('outsider'))).status_code,403)
        self.assertEqual((await self.create('outsider')).status_code,403)
        self.assertEqual((await self.client.patch(url+'/status',headers=self.headers('outsider'),json={'status':'done','version':1})).status_code,403)
        self.assertEqual((await self.client.get(self.path+'/activities')).status_code,401)
        self.assertEqual((await self.client.delete(self.path+'/activities/'+str(uuid4())+'?version=1',headers=self.headers('family'))).status_code,404)

    async def test_idempotent_create_and_reused_payload_rejected(self):
        nonce=str(uuid4())
        first=await self.create(client_id=nonce)
        replay=await self.create(client_id=nonce)
        self.assertEqual(first.json()['activity_id'],replay.json()['activity_id'])
        self.assertEqual((await self.create(client_id=nonce,title='Otro contenido')).status_code,409)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(RoutineActivity)),1)

    async def test_validation_dst_and_bounds(self):
        for changes in ({'activity_date':'2026-02-30'},{'title':' '},{'activity_time':'10:30:01'},{'activity_time':'10:30+03:00'},{'activity_date':'2026-09-06','activity_time':'00:30'},{'activity_date':'2026-04-04','activity_time':'23:30'},{'patient_id':str(uuid4())}):
            response=await self.create(**changes)
            self.assertEqual(response.status_code,422,(changes,response.text))
        self.assertEqual((await self.client.get(self.path+'/activities?on=9999-12-31',headers=self.headers('family'))).status_code,422)

    async def test_order_pagination_and_day_boundary(self):
        from datetime import datetime, timezone, timedelta
        async with self.sessions() as db:
            for index in range(23):
                db.add(RoutineActivity(patient_id=self.patient.id,author_id=self.users['family'].id,client_id=uuid4(),title='Actividad '+str(index),notes='',scheduled_at=datetime(2026,10,20,3,0,tzinfo=timezone.utc)+timedelta(minutes=index)))
            await db.commit()
        first=(await self.client.get(self.path+'/activities?on=2026-10-20',headers=self.headers('family'))).json()
        second=(await self.client.get(self.path+'/activities?on=2026-10-20&page=2',headers=self.headers('family'))).json()
        self.assertEqual(len(first['items']),20)
        self.assertTrue(first['has_more'])
        self.assertEqual(len(second['items']),3)
        self.assertFalse(second['has_more'])
        self.assertEqual(first['items'][0]['activity_time'],'00:00')
        self.assertEqual((await self.client.get(self.path+'/activities?on=2026-10-19',headers=self.headers('family'))).json()['items'],[])
    async def test_assistant_uses_only_authorized_seven_day_routine(self):
        from datetime import datetime, time, timedelta, timezone
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from app.features.routine import SANTIAGO
        day=datetime.now(timezone.utc).astimezone(SANTIAGO).date()
        await self.create(activity_date=day.isoformat(),activity_time='12:00',title='Rutina autorizada')
        await self.create(activity_date=(day-timedelta(days=2)).isoformat(),title='Pasada excluida')
        await self.create(activity_date=(day+timedelta(days=9)).isoformat(),title='Lejana excluida')
        async with self.sessions() as db:
            other=Patient(id=uuid4(),full_name='Otra persona ficticia',birth_date=date(1950,1,1),conditions=[])
            db.add(other);await db.flush()
            db.add(RoutineActivity(patient_id=other.id,author_id=self.users['outsider'].id,client_id=uuid4(),title='Privada ajena',notes='',scheduled_at=datetime.combine(day,time(12),tzinfo=SANTIAGO)))
            await db.commit()
        with patch('app.features.assistant_router.get_settings',return_value=SimpleNamespace(ai_enabled=True,nvidia_api_key='synthetic-not-live',ai_model='test')),patch('app.features.assistant_router.generate_answer',new=AsyncMock(return_value='Resumen ficticio')) as provider:
            response=await self.client.post(self.path+'/assistant/messages',headers=self.headers('family'),json={'text':'Explica brevemente la información disponible'})
            self.assertEqual(response.status_code,200,response.text)
            context=provider.await_args.args[0]['rutina_registrada']
            self.assertEqual(len(context['actividades']),1)
            self.assertEqual(context['actividades'][0]['actividad'],'Rutina autorizada')
            self.assertNotIn('patient_id',str(context))
            self.assertEqual((await self.client.post(self.path+'/assistant/messages',headers=self.headers('outsider'),json={'text':'Ajena'})).status_code,403)
            self.assertEqual(provider.await_count,1)
