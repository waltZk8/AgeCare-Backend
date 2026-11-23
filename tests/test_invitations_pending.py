"""Pending invitations: authenticated ownership and token fallback regression tests."""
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
from app.features.email_confirmation import token_digest
from app.features.circle_router import InvitationRequest
from app.models.user import User
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.circle import CircleInvitation
from app.models.enums import RoleType


class PendingInvitationTests(unittest.IsolatedAsyncioTestCase):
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
        self.settings_patch=patch('app.features.email_confirmation.get_settings',return_value=SimpleNamespace(email_enabled=True,brevo_api_key=SecretStr('synthetic-not-live'),email_from='agecare@example.com',app_public_url='https://agecare.example.com'))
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

    async def invitation(self, **overrides):
        values = dict(id=uuid4(), patient_id=self.patient.id, created_by=self.owner.id,
                      email=self.caregiver.email, role=RoleType.CAREGIVER,
                      token_hash=token_digest(str(uuid4())),
                      expires_at=datetime.now(timezone.utc)+timedelta(days=1))
        values.update(overrides)
        async with self.sessions() as db:
            row=CircleInvitation(**values); db.add(row); await db.commit()
        return row

    async def pending(self, user=None):
        return await self.client.get('/api/v1/invitations/pending', headers=self.headers(user or self.caregiver))

    async def action(self, row, action='accept', user=None):
        return await self.client.post(f'/api/v1/invitations/{row.id}/{action}', headers=self.headers(user or self.caregiver))

    async def test_pending_fields_cache_order_limit_no_token(self):
        now=datetime.now(timezone.utc)
        for hours in reversed(range(1,13)):
            await self.invitation(expires_at=now+timedelta(hours=hours))
        result=await self.pending()
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.headers['cache-control'],'private, no-store')
        self.assertNotIn('token',result.text.casefold())
        items=result.json()['items']; self.assertEqual(len(items),10)
        self.assertEqual([x['expires_at'] for x in items],sorted(x['expires_at'] for x in items))
        self.assertEqual(set(items[0]),{'invitation_id','patient_name','responsible_name','role','expires_at'})
        self.assertEqual(items[0]['patient_name'],self.patient.full_name)
        self.assertEqual(items[0]['responsible_name'],self.owner.full_name)

    async def test_other_email_and_missing_id_identical_404(self):
        row=await self.invitation(email=self.other.email)
        self.assertEqual((await self.pending()).json(),{'items':[]})
        for action in ['accept','decline']:
            foreign=await self.action(row,action)
            missing=await self.action(SimpleNamespace(id=uuid4()),action)
            self.assertEqual(foreign.status_code, 404)
            self.assertEqual(missing.status_code, 404)
            foreign_error = foreign.json()["error"]
            missing_error = missing.json()["error"]
            for field in ("code", "message", "details"):
                self.assertEqual(foreign_error[field], missing_error[field])

    async def test_profile_mismatch_hidden(self):
        row=await self.invitation(role=RoleType.ELDER)
        self.assertEqual((await self.pending()).json(),{'items':[]})
        for action in ['accept','decline']:
            self.assertEqual((await self.action(row,action)).status_code,404)

    async def test_expired_accepted_declined_hidden_and_unusable(self):
        now=datetime.now(timezone.utc)
        for override in [dict(expires_at=now-timedelta(seconds=1)),dict(accepted_at=now),dict(declined_at=now)]:
            row=await self.invitation(**override)
            for action in ['accept','decline']:
                self.assertEqual((await self.action(row,action)).status_code,404)
        self.assertEqual((await self.pending()).json(),{'items':[]})

    async def test_unconfirmed_rejected_on_all_routes(self):
        row=await self.invitation()
        async with self.sessions() as db:
            user=await db.get(User,self.caregiver.id);user.email_verified=False;await db.commit()
        for response in [await self.pending(),await self.action(row),await self.action(row,'decline')]:
            self.assertEqual(response.status_code,403)
            self.assertEqual(response.json()['error']['code'],'EMAIL_NOT_VERIFIED')

    async def test_missing_auth_401_on_all_routes(self):
        for method,path in [('GET','pending'),('POST',f'{uuid4()}/accept'),('POST',f'{uuid4()}/decline')]:
            response=await self.client.request(method,f'/api/v1/invitations/{path}')
            self.assertEqual(response.status_code,401)

    async def test_accept_once_exact_response_and_one_membership(self):
        row=await self.invitation()
        first=await self.action(row)
        self.assertEqual(first.status_code,200)
        self.assertEqual(first.json(),{'patient_id':str(self.patient.id),'role':'caregiver'})
        self.assertEqual((await self.action(row)).status_code,404)
        self.assertEqual((await self.pending()).json(),{'items':[]})
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(PatientMember).where(PatientMember.user_id==self.caregiver.id)),1)

    async def test_decline_once_and_token_fallback_rejects(self):
        code='123456789012';row=await self.invitation(token_hash=token_digest(code))
        self.assertEqual((await self.action(row,'decline')).status_code,200)
        self.assertEqual((await self.action(row,'decline')).status_code,404)
        self.assertEqual((await self.action(row)).status_code,404)
        self.assertEqual((await self.pending()).json(),{'items':[]})
        for path in ['accept','preview']:
            response=await self.client.post(f'/api/v1/invitations/{path}',headers=self.headers(self.caregiver),json={'token':code})
            self.assertEqual(response.status_code,400)
            self.assertEqual(response.json()['error']['code'],'INVALID_INVITATION')
        async with self.sessions() as db:
            record=await db.get(CircleInvitation,row.id)
            self.assertIsNotNone(record.declined_at);self.assertIsNone(record.accepted_at)

    async def test_old_numeric_code_accept_still_works(self):
        code='123456789012';await self.invitation(token_hash=token_digest(code))
        response=await self.client.post('/api/v1/invitations/accept',headers=self.headers(self.caregiver),json={'token':code,'expected_patient_id':str(self.patient.id)})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{'patient_id':str(self.patient.id),'role':'caregiver'})

    async def test_email_normalization_preserves_existing_semantics(self):
        email=InvitationRequest(email='  CAREGIVER@EXAMPLE.COM  ',role=RoleType.CAREGIVER).email
        row=await self.invitation(email=email)
        self.assertEqual(len((await self.pending()).json()['items']),1)
        self.assertEqual((await self.action(row)).status_code,200)
        # Raw persisted whitespace was never stripped by token accept.
        raw=await self.invitation(email=' caregiver@example.com ')
        self.assertEqual((await self.pending()).json(),{'items':[]})
        self.assertEqual((await self.action(raw)).status_code,404)

    async def test_unicode_casefold_matches_token_semantics(self):
        async with self.sessions() as db:
            user=await db.get(User,self.caregiver.id);user.email='strasse@example.com';await db.commit()
        invitation_email = 'Stra\u00dfe@example.com'
        self.assertEqual(invitation_email.casefold(), 'strasse@example.com')
        row = await self.invitation(email=invitation_email)
        self.assertEqual(len((await self.pending()).json()['items']),1)
        self.assertEqual((await self.action(row)).status_code,200)

    async def test_already_member_conflict(self):
        row=await self.invitation()
        async with self.sessions() as db:
            db.add(PatientMember(patient_id=self.patient.id,user_id=self.caregiver.id,role=RoleType.CAREGIVER,is_owner=False));await db.commit()
        response=await self.action(row)
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['error']['code'],'ALREADY_MEMBER')

    async def test_elder_already_linked_other_patient(self):
        async with self.sessions() as db:
            user=await db.get(User,self.caregiver.id);user.profile_role=RoleType.ELDER
            patient=Patient(id=uuid4(),full_name='Otra ficha',birth_date=date(1950,1,1),conditions=[])
            db.add(patient);await db.flush()
            db.add(PatientMember(patient_id=patient.id,user_id=user.id,role=RoleType.ELDER,is_owner=False));await db.commit()
        row=await self.invitation(role=RoleType.ELDER)
        response=await self.action(row)
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['error']['code'],'ELDER_ALREADY_LINKED')

    async def test_elder_patient_already_occupied(self):
        async with self.sessions() as db:
            user=await db.get(User,self.caregiver.id);user.profile_role=RoleType.ELDER
            db.add(PatientMember(patient_id=self.patient.id,user_id=self.other.id,role=RoleType.ELDER,is_owner=False));await db.commit()
        row=await self.invitation(role=RoleType.ELDER)
        response=await self.action(row)
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['error']['code'],'ELDER_ALREADY_LINKED')

    async def test_archived_patient_cannot_join_and_is_not_listed(self):
        row=await self.invitation()
        async with self.sessions() as db:
            patient=await db.get(Patient,self.patient.id);patient.archived_at=datetime.now(timezone.utc);await db.commit()
        self.assertEqual((await self.pending()).json(),{'items':[]})
        response=await self.action(row)
        self.assertEqual(response.status_code,409);self.assertEqual(response.json()['error']['code'],'PATIENT_ARCHIVED')

    async def test_rate_limits_pending_accept_decline(self):
        for action in ['pending','accept','decline']:
            _hits.clear()
            row=SimpleNamespace(id=uuid4())
            for _ in range(20):
                result=await self.pending() if action=='pending' else await self.action(row,action)
                self.assertEqual(result.status_code,200 if action=='pending' else 404)
            result=await self.pending() if action=='pending' else await self.action(row,action)
            self.assertEqual(result.status_code,429)

    async def test_audit_logs_only_ids(self):
        row=await self.invitation()
        with self.assertLogs('agecare.invitations',level='INFO') as logs:
            self.assertEqual((await self.action(row)).status_code,200)
        output=' '.join(logs.output)
        self.assertIn(str(row.id),output)
        for private in [self.caregiver.email,self.caregiver.full_name,self.patient.full_name,row.token_hash]:
            self.assertNotIn(private,output)
