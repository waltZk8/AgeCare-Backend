import base64
import io
import unittest
from datetime import date
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch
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
from app.models.shared_care import CirclePhoto, PhotoStorageLock


def picture(size=(8, 8)):
    image = Image.new('RGB', size, color='#3545b4')
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


class SharedCareTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_detail_role_is_current_membership_not_profile(self):
        for role in ['family','caregiver','doctor','elder']:
            response=await self.client.get(self.path,headers=self.headers(role))
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()['role'],role)

    async def test_controls_author_edit_conflict_and_elder_read_only(self):
        created = await self.client.post(self.path+'/controls', headers=self.headers('family'), json={'control_date':'2026-10-20', 'notes':'Control ficticio'})
        self.assertEqual(created.status_code, 201)
        row = created.json()
        for role in ['family','caregiver','doctor','elder']:
            response = await self.client.get(self.path+'/controls', headers=self.headers(role))
            self.assertEqual(response.json()['items'][0]['control_id'], row['control_id'])
            self.assertEqual(response.headers['cache-control'], 'private, no-store')
        url = self.path+'/controls/'+row['control_id']
        changed = await self.client.patch(url, headers=self.headers('family'), json={'control_date':'2026-10-22','notes':'Fecha modificada','version':1})
        self.assertEqual(changed.json()['version'], 2)
        stale = await self.client.patch(url, headers=self.headers('family'), json={'control_date':'2026-10-21','notes':'Cambio antiguo','version':1})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual((await self.client.delete(url+'?version=2', headers=self.headers('elder'))).status_code, 403)
        self.assertEqual((await self.client.post(self.path+'/controls', headers=self.headers('elder'), json={'control_date':'2026-10-20','notes':'No autorizado'})).status_code,403)
        self.assertEqual((await self.client.delete(url+'?version=2', headers=self.headers('family'))).status_code, 204)

    async def test_control_date_validation_and_cross_circle_denial(self):
        for payload in [{'control_date':'2026-02-30','notes':'Fecha inválida'}, {'control_date':'2026-10-20','notes':'   '}]:
            self.assertEqual((await self.client.post(self.path+'/controls', headers=self.headers('family'), json=payload)).status_code,422)
        self.assertEqual((await self.client.get(self.path+'/controls', headers=self.headers('outsider'))).status_code,403)

    async def test_control_changes_invalidate_the_reminder_calendar(self):
        payload = {'control_date': '2026-12-01', 'notes': 'Control de prueba'}
        with patch('app.features.shared_care.notify_agenda_changed', new_callable=AsyncMock) as hint:
            created = await self.client.post(self.path+'/controls', headers=self.headers('family'), json=payload)
            self.assertEqual(created.status_code, 201)
            url = self.path+'/controls/'+created.json()['control_id']
            changed = await self.client.patch(url, headers=self.headers('family'), json={**payload, 'version': 1})
            self.assertEqual(changed.status_code, 200)
            stale = await self.client.delete(url+'?version=1', headers=self.headers('caregiver'))
            self.assertEqual(stale.status_code, 409)
            forbidden_delete = await self.client.delete(url+'?version=2', headers=self.headers('elder'))
            self.assertEqual(forbidden_delete.status_code, 403)
            deleted = await self.client.delete(url+'?version=2', headers=self.headers('family'))
            self.assertEqual(deleted.status_code, 204)
            self.assertEqual(hint.await_args_list, [call(self.patient.id)] * 3)
        self.assertEqual((await self.client.get(self.path+'/photos', headers=self.headers('outsider'))).status_code,403)

    async def upload(self, role='family', raw=None):
        return await self.client.post(self.path+'/photos', headers=self.headers(role), json={
            'caption':'Recuerdo ficticio <script>', 'image_base64':base64.b64encode(raw if raw is not None else picture()).decode()})

    async def test_family_upload_elder_view_private_and_delete(self):
        created = await self.upload()
        self.assertEqual(created.status_code,201)
        photo_id = created.json()['photo_id']
        listing = await self.client.get(self.path+'/photos', headers=self.headers('elder'))
        self.assertFalse(listing.json()['can_upload'])
        self.assertNotIn('image_base64', listing.text)
        url = self.path+'/photos/'+photo_id
        viewed = await self.client.get(url, headers=self.headers('elder'))
        self.assertEqual(viewed.status_code,200)
        self.assertEqual(viewed.headers['cache-control'],'private, no-store')
        with Image.open(io.BytesIO(base64.b64decode(viewed.json()['image_base64']))) as image:
            self.assertEqual(image.format,'JPEG')
            self.assertFalse(image.getexif())
        self.assertEqual((await self.client.get(url, headers=self.headers('outsider'))).status_code,403)
        self.assertEqual((await self.client.get(url)).status_code,401)
        self.assertEqual((await self.client.get(self.path+'/photos/'+str(uuid4()), headers=self.headers('elder'))).status_code,404)
        for role in ['elder','doctor']:
            self.assertEqual((await self.upload(role)).status_code,403)
            self.assertEqual((await self.client.delete(url, headers=self.headers(role))).status_code,403)
        self.assertEqual((await self.client.delete(url, headers=self.headers('caregiver'))).status_code,403)
        self.assertEqual((await self.client.delete(url, headers=self.headers('family'))).status_code,204)
        self.assertEqual((await self.client.get(url, headers=self.headers('elder'))).status_code,404)

    async def test_caregiver_pro_reads_recuerdos_but_cannot_upload(self):
        from app.features.caregiver_plan import set_caregiver_plan
        async with self.sessions() as db:
            await set_caregiver_plan(db,self.users['caregiver'].id,True)
            await db.commit()
        self.assertFalse((await self.client.get(self.path+'/photos', headers=self.headers('caregiver'))).json()['can_upload'])
        self.assertEqual((await self.upload('caregiver')).status_code,403)
        created = await self.upload('family')
        self.assertEqual(created.status_code,201)
        photo_id = created.json()['photo_id']
        self.assertEqual((await self.client.get(self.path+'/photos/'+photo_id, headers=self.headers('caregiver'))).status_code,200)
        listing = (await self.client.get(self.path+'/photos',headers=self.headers('family'))).json()
        self.assertTrue(listing['items'][0]['can_delete'])
        self.assertEqual((await self.client.post(self.path+'/photos',headers=self.headers('outsider'),json={'caption':'No permitido','image_base64':base64.b64encode(picture()).decode()})).status_code,403)

    async def test_detailed_camera_jpeg_fits_storage_after_normalization(self):
        from random import Random
        image = Image.frombytes('RGB', (1200, 1200), Random(42).randbytes(1200 * 1200 * 3))
        source = io.BytesIO()
        image.save(source, format='JPEG', quality=90)
        self.assertLess(len(source.getvalue()), 2 * 1024 * 1024)
        response = await self.upload(raw=source.getvalue())
        self.assertEqual(response.status_code, 201, response.text)
        read = await self.client.get(self.path+'/photos/'+response.json()['photo_id'], headers=self.headers('elder'))
        self.assertLessEqual(len(base64.b64decode(read.json()['image_base64'])), 512 * 1024)

    async def test_invalid_images_and_body_limit(self):
        self.assertEqual((await self.upload(raw=b'<svg onload="alert(1)"></svg>')).status_code,422)
        self.assertEqual((await self.upload(raw=picture((4000,4000)))).status_code,422)
        response = await self.client.post(self.path+'/photos', headers=self.headers('family'), content=b' '* (3*1024*1024+1))
        self.assertEqual(response.status_code,413)

    async def test_photo_quota_and_space_released_after_delete(self):
        async with self.sessions() as db:
            for index in range(20):
                db.add(CirclePhoto(patient_id=self.patient.id,author_id=self.users['family'].id,caption=str(index),image=picture()))
            await db.commit()
            photo = await db.scalar(select(CirclePhoto))
            photo_id = photo.id
        self.assertEqual((await self.upload()).status_code,409)
        self.assertEqual((await self.client.delete(self.path+'/photos/'+str(photo_id), headers=self.headers('family'))).status_code,204)
        self.assertEqual((await self.upload()).status_code,201)

    async def test_assistant_reads_controls_of_authorized_circle_only(self):
        await self.client.post(self.path+'/controls',headers=self.headers('family'),json={'control_date':'2026-10-20','notes':'Seguimiento ficticio'})
        settings=SimpleNamespace(ai_enabled=True,nvidia_api_key='synthetic-not-live',ai_model='synthetic')
        with patch('app.features.assistant_router.get_settings',return_value=settings), patch('app.features.assistant_router.generate_answer',new_callable=AsyncMock,return_value='Control registrado.') as provider:
            response=await self.client.post(self.path+'/assistant/messages',headers=self.headers('elder'),json={'text':'¿Qué control hay?'})
            self.assertEqual(response.status_code,200)
            context=provider.await_args.args[0]
            self.assertEqual(context['controles_registrados'],[{'fecha':'2026-10-20','notas':'Seguimiento ficticio'}])
            self.assertNotIn(str(self.patient.id),str(context))
            provider.reset_mock()
            denied=await self.client.post(self.path+'/assistant/messages',headers=self.headers('outsider'),json={'text':'¿Qué control hay?'})
            self.assertEqual(denied.status_code,403)
            provider.assert_not_awaited()

    async def categorized_upload(self, role='family', category='clinical', control=None):
        payload = {'caption': 'Foto QA', 'image_base64': base64.b64encode(picture()).decode(), 'category': category}
        if control is not None:
            payload['control_id'] = str(control)
        return await self.client.post(self.path+'/photos', headers=self.headers(role), json=payload)

    async def test_d1_categories_and_legacy_are_separate(self):
        general = await self.upload()
        clinical = await self.categorized_upload('doctor')
        self.assertEqual(clinical.status_code, 201, clinical.text)
        for category, expected in [('general', general.json()['photo_id']), ('clinical', clinical.json()['photo_id'])]:
            feed = (await self.client.get(self.path+'/photos', params={'category':category}, headers=self.headers('elder'))).json()
            self.assertTrue(feed['photo_categories'])
            self.assertEqual([row['photo_id'] for row in feed['items']], [expected])
            self.assertEqual(feed['items'][0]['category'], category)
            self.assertFalse(feed['can_upload'])
        legacy = (await self.client.get(self.path+'/photos', headers=self.headers('family'))).json()
        self.assertEqual([row['photo_id'] for row in legacy['items']], [general.json()['photo_id']])
        for role in ['family','doctor']:
            self.assertTrue((await self.client.get(self.path+'/photos?category=clinical', headers=self.headers(role))).json()['can_upload'])
        self.assertFalse((await self.client.get(self.path+'/photos?category=clinical', headers=self.headers('caregiver'))).json()['can_upload'])
        self.assertEqual((await self.categorized_upload('elder')).status_code,403)
        self.assertEqual((await self.categorized_upload(category='unknown')).status_code,422)

    async def test_d1_doctor_has_only_clinical_and_deletes_only_own(self):
        general = (await self.upload()).json()['photo_id']
        own = await self.categorized_upload('doctor')
        self.assertEqual(own.status_code,201,own.text)
        other = (await self.categorized_upload('family')).json()['photo_id']
        self.assertEqual((await self.client.get(self.path+'/photos',headers=self.headers('doctor'))).status_code,403)
        for ident in [general,other,own.json()['photo_id']]:
            url=self.path+'/photos/'+ident
            self.assertEqual((await self.client.get(url,headers=self.headers('doctor'))).status_code,403 if ident==general else 200)
            expected=204 if ident==own.json()['photo_id'] else 403
            self.assertEqual((await self.client.delete(url,headers=self.headers('doctor'))).status_code,expected)
        self.assertEqual((await self.upload('doctor')).status_code,403)

    async def test_d1_control_link_survives_delete_and_rejects_other_circle(self):
        control=(await self.client.post(self.path+'/controls',headers=self.headers('family'),json={'control_date':'2026-12-01','notes':'QA'})).json()['control_id']
        created=await self.categorized_upload(control=control)
        self.assertEqual(created.status_code,201,created.text)
        ident=created.json()['photo_id']
        self.assertEqual((await self.categorized_upload(category='general',control=control)).status_code,422)
        from app.models.shared_care import CareControl
        async with self.sessions() as db:
            other=Patient(id=uuid4(),full_name='Otro círculo',birth_date=date(1950,1,1),conditions=[])
            db.add(other); await db.flush()
            alien=CareControl(patient_id=other.id,author_id=self.users['family'].id,control_date=date(2026,12,1),notes='Privado')
            db.add(alien); await db.commit()
        for foreign in [alien.id,uuid4()]:
            self.assertEqual((await self.categorized_upload(control=foreign)).status_code,404)
        self.assertEqual((await self.client.delete(self.path+'/controls/'+control+'?version=1',headers=self.headers('family'))).status_code,204)
        feed=(await self.client.get(self.path+'/photos?category=clinical',headers=self.headers('elder'))).json()
        self.assertIsNone(feed['items'][0]['control_id'])
        self.assertEqual((await self.client.get(self.path+'/photos/'+ident,headers=self.headers('elder'))).status_code,200)

    async def test_d1_category_quotas_and_global_limit_remain(self):
        async with self.sessions() as db:
            for i in range(20):
                db.add(CirclePhoto(patient_id=self.patient.id,author_id=self.users['family'].id,caption=str(i),image=picture()))
            await db.commit()
        blocked=await self.upload()
        self.assertEqual(blocked.status_code,409)
        self.assertIn('recuerdos',blocked.text.lower())
        self.assertEqual((await self.categorized_upload()).status_code,201)
        async with self.sessions() as db:
            for i in range(19):
                db.add(CirclePhoto(patient_id=self.patient.id,author_id=self.users['family'].id,category='clinical',caption=str(i),image=picture()))
            await db.commit()
        blocked=await self.categorized_upload()
        self.assertEqual(blocked.status_code,409)
        self.assertIn('clínicas',blocked.text.lower())
        async with self.sessions() as db:
            other=Patient(id=uuid4(),full_name='QA',birth_date=date(1950,1,1),conditions=[])
            db.add(other); await db.flush()
            for i in range(160):
                db.add(CirclePhoto(patient_id=other.id,author_id=self.users['family'].id,caption=str(i),image=picture()))
            one=await db.scalar(select(CirclePhoto).where(CirclePhoto.patient_id==self.patient.id,CirclePhoto.category=='general'))
            await db.delete(one); await db.commit()
        self.assertEqual((await self.upload()).status_code,201)
        # Category still has room, but the existing global 200-photo cap wins.
        async with self.sessions() as db:
            row=await db.scalar(select(CirclePhoto).where(CirclePhoto.patient_id==self.patient.id,CirclePhoto.category=='clinical'))
            row.category='general'; await db.commit()
        _hits.clear()
        blocked=await self.categorized_upload()
        self.assertEqual(blocked.status_code,409)
        self.assertIn('piloto',blocked.text)

    async def test_d1_cross_circle_and_removed_members_rejected_for_all_photo_operations(self):
        from sqlalchemy import delete
        ident=(await self.categorized_upload('doctor'))
        self.assertEqual(ident.status_code,201,ident.text)
        photo=ident.json()['photo_id']
        async with self.sessions() as db:
            other=Patient(id=uuid4(),full_name='Otro círculo QA',birth_date=date(1950,1,1),conditions=[])
            db.add(other); await db.flush()
            db.add(PatientMember(patient_id=other.id,user_id=self.users['outsider'].id,role=RoleType.FAMILY,is_owner=True))
            await db.commit()
        for verb,path in [('GET','/photos?category=clinical'),('GET','/photos/'+photo),('DELETE','/photos/'+photo)]:
            self.assertEqual((await self.client.request(verb,self.path+path,headers=self.headers('outsider'))).status_code,403)
        self.assertEqual((await self.categorized_upload('outsider')).status_code,403)
        for role in ['family','caregiver','doctor','elder']:
            async with self.sessions() as db:
                await db.execute(delete(PatientMember).where(PatientMember.patient_id==self.patient.id,PatientMember.user_id==self.users[role].id))
                await db.commit()
            for verb,path in [('GET','/photos?category=clinical'),('GET','/photos/'+photo),('DELETE','/photos/'+photo)]:
                self.assertEqual((await self.client.request(verb,self.path+path,headers=self.headers(role))).status_code,403)
            _hits.clear()
            self.assertEqual((await self.categorized_upload(role)).status_code,403)
        self.assertEqual((await self.client.get(self.path+'/photos/'+photo,headers=self.headers('outsider'))).status_code,403)

    async def test_d1_reporting_cannot_bypass_photo_visibility(self):
        general=(await self.upload()).json()['photo_id']
        clinical=(await self.categorized_upload('doctor')).json()['photo_id']
        with patch('app.features.moderation.console_client.configured',return_value=False):
            for ident, expected in [(general,404),(clinical,201)]:
                response=await self.client.post('/api/v1/moderation/reports',headers=self.headers('doctor'),json={
                    'content_type':'photo','content_ref':ident,'reason':'QA visibilidad'})
                self.assertEqual(response.status_code,expected,response.text)
