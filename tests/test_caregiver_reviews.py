import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4
from unittest.mock import AsyncMock, patch
from sqlalchemy import select, func, text
from sqlalchemy.exc import IntegrityError
from app.models.caregiver_review import CaregiverReview
from app.models.content_report import ContentReport
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.enums import RoleType
from app.models.marketplace import CaregiverListing
from app.models.console_feed import ConsoleFeedItem
from app.models.user import User
from pydantic import SecretStr
from app.features.admin_notifications import apply_decision
import test_marketplace as shared


class CaregiverReviewTests(unittest.IsolatedAsyncioTestCase):
    password='synthetic-not-for-login'
    asyncTearDown=shared.MarketplaceTests.asyncTearDown
    headers=shared.MarketplaceTests.headers
    request=shared.MarketplaceTests.request
    begin=shared.MarketplaceTests.begin

    async def asyncSetUp(self):
        await shared.MarketplaceTests.asyncSetUp(self)
        self.enterContext(patch('app.features.marketplace.notify_user',new=AsyncMock()))
        self.enterContext(patch('app.core.database.AsyncSessionLocal',self.sessions))
        self.schedule=self.enterContext(patch('app.integrations.console_delivery.schedule',new=AsyncMock()))
        r=await self.request('PUT','/profile','caregiver',json=self.profile)
        self.assertEqual(r.status_code,200,r.text)
        self.review_path=f'/caregivers/{self.users["caregiver"].id}/reviews'

    async def post(self,role='family',data=None):
        return await self.request('POST',self.review_path,role,json=data or {'stars':4,'comment':'Comentario de prueba'})

    async def share(self,author='family',caregiver='caregiver',archived=False):
        async with self.sessions() as db:
            patient=Patient(id=uuid4(),full_name='Paciente privado de prueba',birth_date=date(1950,1,1),conditions=[],
                archived_at=datetime.now(timezone.utc) if archived else None)
            db.add(patient);await db.flush()
            db.add_all([PatientMember(patient_id=patient.id,user_id=self.users[author].id,role=RoleType.FAMILY),
                        PatientMember(patient_id=patient.id,user_id=self.users[caregiver].id,role=RoleType.CAREGIVER)])
            await db.commit()
        return patient.id

    async def test_prior_contact_and_identical_retry_changed_payload(self):
        self.assertEqual((await self.post()).status_code,403)
        contact=await self.request('POST','/inquiries',json={'caregiver_id':str(self.users['caregiver'].id),'text':'Contacto de prueba','client_id':str(uuid4())})
        self.assertEqual(contact.status_code,201,contact.text)
        first=await self.post();again=await self.post()
        self.assertEqual(first.status_code,201,first.text);self.assertEqual(first.json(),again.json())
        self.assertNotIn('author_id',first.json());self.assertNotIn('patient_id',first.json())
        changed=await self.post(data={'stars':5,'comment':'Otro comentario'})
        self.assertEqual(changed.status_code,409)
        async with self.sessions() as db:self.assertEqual(await db.scalar(select(func.count()).select_from(CaregiverReview)),1)

    async def test_shared_circle_without_contact_and_cross_circle(self):
        await self.share()
        self.assertEqual((await self.post()).status_code,201)
        await self.share('family2','caregiver2')
        self.assertEqual((await self.post('family2')).status_code,403)
        # Sharing with a different caregiver never grants rights over the target.
        listed=await self.request('GET',self.review_path,'family2')
        self.assertFalse(listed.json()['can_review'])
        self.assertNotIn('Paciente privado',listed.text)
        self.assertNotIn('patient_id',listed.text)

    async def test_archived_circle_does_not_qualify(self):
        await self.share(archived=True)
        self.assertEqual((await self.post()).status_code,403)

    async def test_roles_self_review_and_no_delete_or_edit(self):
        await self.share();created=await self.post()
        for role in ('doctor','elder','caregiver','caregiver2'):
            self.assertEqual((await self.post(role)).status_code,403)
        own=await self.request('GET',self.review_path,'caregiver')
        self.assertEqual(own.status_code,200,own.text);self.assertFalse(own.json()['can_review'])
        self.assertEqual((await self.request('GET',self.review_path,'caregiver2')).status_code,404)
        for method in ('DELETE','PUT','PATCH'):
            r=await self.request(method,self.review_path+'/'+created.json()['id'],'caregiver')
            self.assertIn(r.status_code,(404,405))
        self.assertEqual((await self.request('DELETE',self.review_path,'caregiver')).status_code,405)
        self.assertEqual((await self.request('GET',self.review_path)).json()['review_count'],1)

    async def test_validation_and_database_uniqueness(self):
        await self.share()
        for payload in ({'stars':0,'comment':'x'},{'stars':6,'comment':'x'},{'stars':4.5,'comment':'x'},
                        {'stars':True,'comment':'x'},{'stars':'5','comment':'x'},{'stars':4,'comment':' '},
                        {'stars':4,'comment':'x'*501},{'stars':4,'comment':'Comentario\x00no válido'},
                        {'stars':4,'comment':'x','author_id':str(uuid4())}):
            r=await self.post(data=payload);self.assertEqual(r.status_code,422,r.text)
        self.assertEqual((await self.post()).status_code,201)
        async with self.sessions() as db:
            db.add(CaregiverReview(author_id=self.users['family'].id,caregiver_id=self.users['caregiver'].id,stars=1,comment='Duplicate'))
            with self.assertRaises(IntegrityError):await db.commit()

    async def test_hidden_unpublished_and_console_unapproved_profiles(self):
        await self.share()
        async with self.sessions() as db:
            row=await db.get(CaregiverListing,self.users['caregiver'].id);row.published=False;await db.commit()
        self.assertEqual((await self.post()).status_code,404)
        self.assertEqual((await self.request('GET',self.review_path)).status_code,404)
        async with self.sessions() as db:
            row=await db.get(CaregiverListing,self.users['caregiver'].id);row.published=True;await db.commit()
        with patch('app.features.marketplace.configured',return_value=True):
            self.assertEqual((await self.post()).status_code,404)
            async with self.sessions() as db:
                db.add(ConsoleFeedItem(feed='caregivers',item_id=str(self.users['caregiver'].id),status='approved',updated_at=datetime.now(timezone.utc),payload={}))
                await db.commit()
            self.assertEqual((await self.post()).status_code,201)
        async with self.sessions() as db:
            decision=SimpleNamespace(item_type='caregiver_profile',source_entity_id=self.users['caregiver'].id,
                action='remove',moderation_item_id=uuid4(),decided_at=datetime.now(timezone.utc))
            await apply_decision(db,decision);await db.commit()
        self.assertEqual((await self.request('GET',self.review_path)).status_code,404)
        self.assertEqual((await self.post()).status_code,404)

    async def test_average_count_report_queue_and_moderation_restore_without_deletion(self):
        await self.share();await self.share('family2')
        first=await self.post(data={'stars':5,'comment':'Experiencia de prueba'})
        await self.post('family2',data={'stars':2,'comment':'Otra experiencia de prueba'})
        catalog=(await self.request('GET','/caregivers')).json()['items'][0]
        self.assertEqual((catalog['review_count'],catalog['rating_average']),(2,3.5))
        ident=first.json()['id']
        report=await self.client.post('/api/v1/moderation/reports',headers=self.headers('family2'),
            json={'content_type':'review','content_ref':ident,'reason':'Revisar comentario'})
        self.assertEqual(report.status_code,201,report.text)
        self.schedule.assert_awaited_once()
        async with self.sessions() as db:
            row=await db.get(ContentReport,UUID(report.json()['id']))
            self.assertEqual(row.content_type,'review');self.assertEqual(row.console_state,'pending')
            self.assertEqual(row.console_payload['source_entity_id'],ident)
            self.assertEqual(row.console_payload['item_type'],'review')
            self.assertEqual(row.console_payload['content_snapshot'],{'text':'Experiencia de prueba','rating':5})
            self.assertNotIn('patient_id',str(row.console_payload))
            decision=SimpleNamespace(item_type='review',source_entity_id=UUID(ident),action='remove',moderation_item_id=uuid4(),decided_at=datetime.now(timezone.utc))
            await apply_decision(db,decision);await db.commit()
        hidden=(await self.request('GET',self.review_path)).json()
        self.assertTrue(hidden['already_reviewed']);self.assertFalse(hidden['can_review'])
        self.assertEqual((hidden['review_count'],hidden['rating_average']),(1,2.0))
        self.assertNotIn('Experiencia de prueba',str(hidden['items']))
        catalog=(await self.request('GET','/caregivers')).json()['items'][0]
        self.assertEqual((catalog['review_count'],catalog['rating_average']),(1,2.0))
        denied_report=await self.client.post('/api/v1/moderation/reports',headers=self.headers('family2'),json={'content_type':'review','content_ref':ident,'reason':'Repetido'})
        self.assertEqual(denied_report.status_code,404)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(CaregiverReview)),2)
            decision.action='keep';await apply_decision(db,decision);await db.commit()
        restored=(await self.request('GET',self.review_path)).json()
        self.assertEqual((restored['review_count'],restored['rating_average']),(2,3.5))

    async def test_report_delivery_and_authenticated_remove_keep(self):
        from app.integrations.console_delivery import send_pending
        await self.share();created=await self.post()
        report=await self.client.post('/api/v1/moderation/reports',headers=self.headers('family'),
            json={'content_type':'review','content_ref':created.json()['id'],'reason':'Reporte de prueba'})
        ident=UUID(report.json()['id'])
        client=SimpleNamespace(send_report=AsyncMock(return_value={'created':True}))
        with patch('app.integrations.console_delivery.configured',return_value=True):
            await send_pending(sessions=self.sessions,client=client,only={'reports':[ident]})
        client.send_report.assert_awaited_once()
        self.assertEqual(client.send_report.await_args.args[0]['source_entity_id'],created.json()['id'])
        async with self.sessions() as db:
            self.assertEqual((await db.get(ContentReport,ident)).console_state,'sent')
            await db.execute(text('CREATE TABLE admin_notification_receipts (idempotency_key TEXT PRIMARY KEY)'))
            await db.commit()
        settings=SimpleNamespace(admin_app_notify_token=SecretStr('synthetic-notify-only-for-tests'),admin_rate_limit_per_minute=100)
        notice=dict(type='moderation.decision',moderation_item_id=str(uuid4()),item_type='review',
            source_entity_id=created.json()['id'],decision='rejected',action='remove',decided_at=datetime.now(timezone.utc).isoformat())
        with patch('app.features.admin_notifications.get_settings',return_value=settings):
            denied=await self.client.post('/api/v1/admin/notifications',json=notice,headers={'Idempotency-Key':'remove'})
            self.assertEqual(denied.status_code,401)
            headers={'Authorization':'Bearer synthetic-notify-only-for-tests','Idempotency-Key':'remove'}
            response=await self.client.post('/api/v1/admin/notifications',json=notice,headers=headers)
            self.assertEqual(response.status_code,201,response.text)
            self.assertEqual((await self.request('GET',self.review_path)).json()['review_count'],0)
            notice.update(action='keep',decision='approved');headers['Idempotency-Key']='keep'
            response=await self.client.post('/api/v1/admin/notifications',json=notice,headers=headers)
            self.assertEqual(response.status_code,201,response.text)
        self.assertEqual((await self.request('GET',self.review_path)).json()['review_count'],1)

    async def test_pagination_summary_is_for_all_visible_reviews(self):
        async with self.sessions() as db:
            for n in range(21):
                user=User(id=uuid4(),full_name='Internal private author',email=f'fixture{n}@example.invalid',
                    password_hash='synthetic',profile_role=RoleType.FAMILY,email_verified=True)
                db.add(user);await db.flush()
                db.add(CaregiverReview(author_id=user.id,caregiver_id=self.users['caregiver'].id,stars=3,comment=f'Opinion {n}'))
            await db.commit()
        first=(await self.request('GET',self.review_path)).json()
        second=(await self.request('GET',self.review_path+'?page=2')).json()
        self.assertEqual((len(first['items']),len(second['items'])),(20,1))
        self.assertTrue(first['has_more']);self.assertFalse(second['has_more'])
        self.assertEqual(first['review_count'],21);self.assertEqual(second['rating_average'],3.0)
        self.assertFalse({r['id'] for r in first['items']} & {r['id'] for r in second['items']})
        self.assertNotIn('Internal private author',str(first))

    async def test_unconfirmed_email_and_database_star_range(self):
        await self.share('family2')
        async with self.sessions() as db:
            user=await db.get(User,self.users['family2'].id);user.email_verified=False;await db.commit()
        self.assertEqual((await self.post('family2')).status_code,403)
        async with self.sessions() as db:
            db.add(CaregiverReview(author_id=self.users['family'].id,caregiver_id=self.users['caregiver'].id,stars=0,comment='Invalid'))
            with self.assertRaises(IntegrityError):await db.commit()

    async def test_empty_summary_and_unauthenticated(self):
        r=await self.request('GET',self.review_path)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual((r.json()['review_count'],r.json()['rating_average']),(0,None))
        r=await self.client.get(self.path+self.review_path)
        self.assertEqual(r.status_code,401)
