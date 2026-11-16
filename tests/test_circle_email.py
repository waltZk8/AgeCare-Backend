"""Recorrido HTTP con base efímera y proveedor de correo sustituido."""
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4
import httpx
from pydantic import SecretStr
from sqlalchemy import JSON, select, func, event
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.main import app
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import hash_password, create_access_token
from app.features.email_confirmation import confirmation_email, token_digest
from app.models.user import User
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.circle import CircleMessage, CircleInvitation, EmailConfirmation
from app.models.enums import RoleType

class CircleEmailTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = hash_password("Synthetic123!")

    async def asyncSetUp(self):
        _hits.clear()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        @event.listens_for(self.engine.sync_engine,"connect")
        def foreign_keys(connection, _):
            cursor=connection.cursor(); cursor.execute("PRAGMA foreign_keys=ON"); cursor.close()
        # Sustitución exclusiva de tipos PostgreSQL en esta base de pruebas.
        self.original_types = {key:Patient.__table__.c[key].type for key in ["conditions","extra"]}
        for key in self.original_types: Patient.__table__.c[key].type=JSON()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions=async_sessionmaker(self.engine,expire_on_commit=False)
        async def database():
            async with self.sessions() as db: yield db
        app.dependency_overrides[get_db]=database
        self.deliveries=[]
        async def delivery(user,url): self.deliveries.append((user.email,url)); return True
        self.mail_patch=patch('app.features.email_confirmation.send_confirmation_message',side_effect=delivery)
        self.mail_settings=SimpleNamespace(email_enabled=True,brevo_api_key=SecretStr('synthetic-not-live'),email_from='agecare@example.com',app_public_url='https://agecare.example.com',mobile_only_onboarding=False)
        self.settings_patch=patch('app.features.email_confirmation.get_settings',return_value=self.mail_settings)
        self.mail_patch.start(); self.settings_patch.start()
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver")
        async with self.sessions() as db:
            self.owner=User(id=uuid4(),full_name='Familia ficticia',email='owner@example.com',password_hash=self.password_hash,profile_role=RoleType.FAMILY,email_verified=True)
            self.other=User(id=uuid4(),full_name='Otra cuenta ficticia',email='other@example.com',password_hash=self.password_hash,profile_role=RoleType.FAMILY,email_verified=True)
            self.caregiver=User(id=uuid4(),full_name='Cuidadora ficticia',email='caregiver@example.com',password_hash=self.password_hash,profile_role=RoleType.CAREGIVER,email_verified=True)
            db.add_all([self.owner,self.other,self.caregiver]); await db.flush()
            self.patient=Patient(id=uuid4(),full_name='Persona ficticia',birth_date=date(1950,1,1),conditions=[],notes='Nota ficticia')
            db.add(self.patient); await db.flush()
            db.add(PatientMember(patient_id=self.patient.id,user_id=self.owner.id,role=RoleType.FAMILY,is_owner=True));await db.commit()

    async def asyncTearDown(self):
        self.mail_patch.stop();self.settings_patch.stop();app.dependency_overrides.clear();_hits.clear()
        await self.client.aclose();await self.engine.dispose()
        for key,value in self.original_types.items():Patient.__table__.c[key].type=value

    def headers(self,user): return {"Authorization":"Bearer "+create_access_token(user.id)}
    async def invite(self):
        r=await self.client.post(f'/api/v1/patients/{self.patient.id}/invitations',headers=self.headers(self.owner),json={"email":self.caregiver.email,"role":"caregiver"})
        self.assertEqual(r.status_code,201);return r.json()['token']

    async def test_register_profile_confirmation_is_idempotent_and_hash_only(self):
        r=await self.client.post('/api/v1/auth/register',json={"full_name":"Persona ficticia","email":"doctor@example.com","password":"Synthetic123!","profile_role":"doctor"})
        self.assertEqual(r.status_code,201);body=r.json();self.assertEqual(body['profile_role'],'doctor');self.assertEqual(body['confirmation_status'],'sent');self.assertFalse(body['email_verified'])
        token=self.deliveries[0][1]
        async with self.sessions() as db:
            record=await db.scalar(select(EmailConfirmation));self.assertEqual(record.token_hash,token_digest(token));self.assertNotEqual(record.token_hash,token)
        verified=await self.client.post('/api/v1/auth/verify-email',json={'token':token});self.assertEqual(verified.status_code,200)
        async with self.sessions() as db:used=(await db.scalar(select(EmailConfirmation))).used_at
        repeated=await self.client.post('/api/v1/auth/verify-email',json={'token':token});self.assertEqual(repeated.status_code,200);self.assertTrue(repeated.json()['already_verified'])
        self.assertNotIn('access_token',repeated.json());self.assertEqual(repeated.json()['user_id'],body['user_id'])
        async with self.sessions() as db:self.assertEqual((await db.scalar(select(EmailConfirmation))).used_at,used)
        me=await self.client.get('/api/v1/users/me',headers={'Authorization':'Bearer '+body['access_token']});self.assertTrue(me.json()['email_verified']);self.assertEqual(me.json()['profile_role'],'doctor')
        create=await self.client.post('/api/v1/patients',headers={'Authorization':'Bearer '+body['access_token']},json={'full_name':'Persona ficticia','birth_date':'1950-01-01'});self.assertEqual(create.status_code,403)

    async def test_mobile_confirmation_code_is_bound_to_logged_in_account(self):
        r=await self.client.post('/api/v1/auth/register',headers={'X-AgeCare-Client':'mobile'},json={'full_name':'Cuenta movil ficticia','email':'mobile@example.com','password':'Synthetic123!','profile_role':'family'})
        self.assertEqual(r.status_code,201)
        code=self.deliveries[-1][1]
        self.assertRegex(code,r'^[0-9]{12}$')
        async with self.sessions() as db:
            record=await db.scalar(select(EmailConfirmation).where(EmailConfirmation.user_id==UUID(r.json()['user_id'])))
            self.assertEqual(record.token_hash,token_digest(code))
            self.assertNotEqual(record.token_hash,code)
            self.assertLess((record.expires_at.replace(tzinfo=timezone.utc)-datetime.now(timezone.utc)).total_seconds(),16*60)
        endpoint='/api/v1/auth/verify-email-code'
        self.assertEqual((await self.client.post(endpoint,json={'token':code})).status_code,401)
        self.assertEqual((await self.client.post(endpoint,headers=self.headers(self.other),json={'token':code})).status_code,400)
        self.assertEqual((await self.client.post('/api/v1/auth/verify-email',json={'token':code})).status_code,422)
        own={'Authorization':'Bearer '+r.json()['access_token']}
        ok=await self.client.post(endpoint,headers=own,json={'token':code});self.assertEqual(ok.status_code,200);self.assertEqual(ok.json()['user_id'],r.json()['user_id'])
        again=await self.client.post(endpoint,headers=own,json={'token':code});self.assertEqual(again.status_code,200);self.assertTrue(again.json()['already_verified'])
        me=await self.client.get('/api/v1/users/me',headers=own);self.assertTrue(me.json()['email_verified'])

    async def test_mobile_only_serves_codes_without_client_header(self):
        self.mail_settings.mobile_only_onboarding = True
        response = await self.client.post('/api/v1/auth/register', json={
            'full_name': 'Cuenta de prueba', 'email': 'retirement@example.com',
            'password': 'Synthetic123!', 'profile_role': 'family',
        })
        self.assertEqual(response.status_code, 201)
        self.assertRegex(self.deliveries[-1][1], r'^[0-9]{12}$')
        with patch('app.features.circle_router.get_settings', return_value=self.mail_settings), patch('app.features.circle_router.send_invitation', return_value='sent') as send:
            response = await self.client.post(
                f'/api/v1/patients/{self.patient.id}/invitations',
                headers=self.headers(self.owner),
                json={'email': self.caregiver.email, 'role': 'caregiver'},
            )
        self.assertEqual(response.status_code, 201)
        self.assertRegex(response.json()['token'], r'^[0-9]{12}$')
        self.assertEqual(response.json()['invitation_url'], '')
        self.assertEqual(send.await_args.args[-1], '')

    async def test_mobile_invitation_uses_numeric_code_and_preserves_email_binding(self):
        with patch('app.features.circle_router.send_invitation',return_value='sent'):
            r=await self.client.post(f'/api/v1/patients/{self.patient.id}/invitations',headers={**self.headers(self.owner),'X-AgeCare-Client':'mobile'},json={'email':self.caregiver.email,'role':'caregiver'})
        self.assertEqual(r.status_code,201)
        code=r.json()['token'];self.assertRegex(code,r'^[0-9]{12}$')
        self.assertEqual((await self.client.post('/api/v1/invitations/preview',headers=self.headers(self.other),json={'token':code})).status_code,400)
        preview=await self.client.post('/api/v1/invitations/preview',headers=self.headers(self.caregiver),json={'token':code});self.assertEqual(preview.status_code,200)
        accepted=await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.caregiver),json={'token':code,'expected_patient_id':str(self.patient.id)})
        self.assertEqual(accepted.status_code,200)
        self.assertEqual((await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.caregiver),json={'token':code})).status_code,400)

    async def test_invalid_expired_confirmation_and_resend_replaces_previous(self):
        async with self.sessions() as db:
            user=await db.get(User,self.owner.id);user.email_verified=False;await db.commit()
        send=await self.client.post('/api/v1/auth/confirmation-email',headers=self.headers(self.owner));self.assertEqual(send.json()['confirmation_status'],'sent')
        old=self.deliveries[-1][1]
        cooldown=await self.client.post('/api/v1/auth/confirmation-email',headers=self.headers(self.owner));self.assertEqual(cooldown.json()['confirmation_status'],'cooldown')
        async with self.sessions() as db:
            record=await db.scalar(select(EmailConfirmation));record.created_at=datetime.now(timezone.utc)-timedelta(minutes=2);record.expires_at=datetime.now(timezone.utc)-timedelta(minutes=1);await db.commit()
        self.assertEqual((await self.client.post('/api/v1/auth/verify-email',json={'token':old})).status_code,400)
        await self.client.post('/api/v1/auth/confirmation-email',headers=self.headers(self.owner))
        new=self.deliveries[-1][1];self.assertNotEqual(old,new)
        self.assertEqual((await self.client.post('/api/v1/auth/verify-email',json={'token':old})).status_code,400)
        self.assertEqual((await self.client.post('/api/v1/auth/verify-email',json={'token':new})).status_code,200)

    async def test_invitation_binds_email_and_role_and_cannot_be_reused(self):
        token=await self.invite()
        async with self.sessions() as db:
            row=await db.scalar(select(CircleInvitation));self.assertEqual(row.token_hash,token_digest(token));self.assertFalse(row.accepted_at)
        wrong=await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.other),json={'token':token});self.assertEqual(wrong.status_code,400)
        accepted=await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.caregiver),json={'token':token});self.assertEqual(accepted.status_code,200);self.assertEqual(accepted.json()['role'],'caregiver')
        again=await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.caregiver),json={'token':token});self.assertEqual(again.status_code,400)
        rows=await self.client.get('/api/v1/patients',headers=self.headers(self.caregiver));self.assertEqual(rows.json()['items'][0]['role'],'caregiver');self.assertFalse(rows.json()['items'][0]['is_owner'])
        cannot_invite=await self.client.post(f'/api/v1/patients/{self.patient.id}/invitations',headers=self.headers(self.caregiver),json={'email':'new@example.com','role':'doctor'});self.assertEqual(cannot_invite.status_code,403)

    async def test_unverified_account_cannot_accept_or_invite(self):
        token=await self.invite()
        async with self.sessions() as db:
            user=await db.get(User,self.caregiver.id);user.email_verified=False;owner=await db.get(User,self.owner.id);owner.email_verified=False;await db.commit()
        r=await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.caregiver),json={'token':token});self.assertEqual(r.json()['error']['code'],'EMAIL_NOT_VERIFIED')
        r=await self.client.post(f'/api/v1/patients/{self.patient.id}/invitations',headers=self.headers(self.owner),json={'email':'new@example.com','role':'doctor'});self.assertEqual(r.json()['error']['code'],'EMAIL_NOT_VERIFIED')

    async def test_chat_shared_persistent_and_author_cannot_be_spoofed(self):
        token=await self.invite();await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.caregiver),json={'token':token})
        path=f'/api/v1/patients/{self.patient.id}/messages'
        for user,text in [(self.owner,'Hola, círculo ficticio'),(self.caregiver,'Respuesta de prueba')]:
            r=await self.client.post(path,headers=self.headers(user),json={'text':text});self.assertEqual(r.status_code,201)
        for user in [self.owner,self.caregiver]:
            r=await self.client.get(path,headers=self.headers(user));self.assertEqual(len(r.json()['items']),2);self.assertEqual({item['author_role'] for item in r.json()['items']},{'family','caregiver'})
        spoof=await self.client.post(path,headers=self.headers(self.caregiver),json={'text':'Intento ficticio','author_id':str(self.owner.id)});self.assertEqual(spoof.status_code,422)
        outsider=await self.client.get(path,headers=self.headers(self.other));self.assertEqual(outsider.status_code,403)
        outsider=await self.client.post(path,headers=self.headers(self.other),json={'text':'No autorizado'});self.assertEqual(outsider.status_code,403)
        async with self.sessions() as db:self.assertEqual(await db.scalar(select(func.count()).select_from(CircleMessage)),2)

    async def test_failed_delivery_preserves_account_and_invalid_role_is_rejected(self):
        with patch('app.features.email_confirmation.send_confirmation_message',return_value=False):
            result=await self.client.post('/api/v1/auth/register',json={'full_name':'Familia ficticia','email':'failed@example.com','password':'Synthetic123!','profile_role':'family'})
        self.assertEqual(result.status_code,201);self.assertEqual(result.json()['confirmation_status'],'failed')
        login=await self.client.post('/api/v1/auth/login',json={'email':'failed@example.com','password':'Synthetic123!'});self.assertEqual(login.status_code,200)
        invalid=await self.client.post('/api/v1/auth/register',json={'full_name':'Persona ficticia','email':'invalid@example.com','password':'Synthetic123!','profile_role':'admin'});self.assertEqual(invalid.status_code,422)

    async def test_expired_invitation_does_not_create_membership(self):
        token=await self.invite()
        async with self.sessions() as db:
            invitation=await db.scalar(select(CircleInvitation));invitation.expires_at=datetime.now(timezone.utc)-timedelta(minutes=1);await db.commit()
        r=await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.caregiver),json={'token':token});self.assertEqual(r.status_code,400)
        async with self.sessions() as db:
            self.assertIsNone(await db.scalar(select(PatientMember).where(PatientMember.user_id==self.caregiver.id)))

    def test_branded_email_escapes_names_and_links(self):
        rendered,plain=confirmation_email('<img src=x>','fixture-code','https://agecare.example.com')
        self.assertNotIn('Hola, <img',rendered);self.assertIn('Hola, &lt;img',rendered)
        for value in ['AgeCare','#3545b4','#ece7fa','fixture-code','Confirmar correo']:self.assertIn(value,rendered)
        self.assertIn('fixture-code', rendered)
        self.assertIn('/conectado/#confirmar=fixture-code', plain)
        self.assertIn('24 horas',plain)

    async def test_repeated_confirmation_cannot_confirm_the_authenticated_other_account(self):
        token='idempotent-confirmation-fixture-token-with-entropy'
        async with self.sessions() as db:
            other=await db.get(User,self.other.id);other.email_verified=False
            db.add(EmailConfirmation(user_id=self.owner.id,token_hash=token_digest(token),used_at=datetime.now(timezone.utc),expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
            await db.commit()
        response=await self.client.post('/api/v1/auth/verify-email',headers=self.headers(self.other),json={'token':token})
        self.assertEqual(response.status_code,200);self.assertTrue(response.json()['already_verified']);self.assertEqual(response.json()['user_id'],str(self.owner.id));self.assertNotIn('access_token',response.json());self.assertNotIn('set-cookie',response.headers)
        async with self.sessions() as db:self.assertFalse((await db.get(User,self.other.id)).email_verified)
