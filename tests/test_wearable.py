import hashlib
import hmac
import json
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import httpx
from pydantic import SecretStr
from sqlalchemy import select, func
import test_routine as fixtures
from app.core.exceptions import AppError
from app.features.wearable import window
from app.features.wearable_provider import fetch_spike, normalize, simulate
from app.models.wearable import WearableReading, WearableImport


class WearableTests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(fixtures.RoutineTests.setUpClass.__func__)
    asyncSetUp = fixtures.RoutineTests.asyncSetUp
    asyncTearDown = fixtures.RoutineTests.asyncTearDown
    headers = fixtures.RoutineTests.headers

    async def configure(self, mode='simulated', version=0, role='family', **changes):
        return await self.client.put(self.path+'/wearable/configuration', headers=self.headers(role), json={
            'mode':mode, 'version':version, 'acknowledge_simulation':True, **changes})

    async def sync(self, day='2026-10-01', version=1, role='family', **changes):
        return await self.client.post(self.path+'/wearable/sync', headers=self.headers(role), json={
            'day':day, 'version':version, 'client_id':str(uuid4()), **changes})

    async def read(self, role='family', day='2026-10-01', page=1):
        return await self.client.get(self.path+f'/wearable?on={day}&page={page}', headers=self.headers(role))

    async def test_opt_in_persistent_reading_shared_by_circle(self):
        initial=await self.read()
        self.assertEqual(initial.status_code,200,initial.text)
        self.assertEqual(initial.json()['mode'],'disabled')
        self.assertEqual((await self.configure()).status_code,200)
        result=await self.sync()
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['imported'],18)
        for role in ('family','caregiver','doctor','elder'):
            response=await self.read(role)
            self.assertEqual(response.status_code,200,response.text)
            data=response.json()
            self.assertEqual(len(data['items']),18)
            self.assertTrue(all(row['is_simulated'] for row in data['items']))
            self.assertEqual({row['metric'] for row in data['items']},{'heartrate','spo2','steps'})
            self.assertEqual(data['can_manage'],role=='family')
            self.assertIsNotNone(data['last_sync_at'])
            self.assertEqual(response.headers['cache-control'],'private, no-store')
            self.assertNotIn('application_user_id',response.text)
            self.assertNotIn('hmac',response.text.lower())

    async def test_owner_and_confirmation_required_to_manage(self):
        for role in ('caregiver','doctor','elder','outsider'):
            self.assertEqual((await self.configure(role=role)).status_code,403)
            self.assertEqual((await self.sync(role=role)).status_code,403)
        async with self.sessions() as db:
            from app.models.user import User
            owner=await db.get(User,self.users['family'].id)
            owner.email_verified=False
            await db.commit()
        self.assertEqual((await self.configure()).status_code,403)

    async def test_anonymous_outsider_and_other_patient_denied(self):
        self.assertEqual((await self.client.get(self.path+'/wearable?on=2026-10-01')).status_code,401)
        self.assertEqual((await self.read('outsider')).status_code,403)
        await self.configure();await self.sync()
        from app.models.patient import Patient
        from app.models.patient_member import PatientMember
        from app.models.enums import RoleType
        async with self.sessions() as db:
            other=Patient(id=uuid4(),full_name='Otro círculo ficticio',birth_date=date(1950,1,1),conditions=[])
            db.add(other);await db.flush()
            db.add(PatientMember(patient_id=other.id,user_id=self.users['outsider'].id,role=RoleType.FAMILY,is_owner=True))
            await db.commit()
        response=await self.client.get(f'/api/v1/patients/{other.id}/wearable?on=2026-10-01',headers=self.headers('outsider'))
        self.assertEqual(response.json()['items'],[])

    async def test_consent_modes_and_versions_enforced(self):
        self.assertEqual((await self.configure(acknowledge_simulation=False)).status_code,422)
        self.assertEqual((await self.configure(mode='spike')).status_code,503)
        self.assertEqual((await self.configure(mode='unknown')).status_code,422)
        self.assertEqual((await self.configure()).status_code,200)
        self.assertEqual((await self.configure(mode='disabled')).status_code,409)
        self.assertEqual((await self.sync(version=2)).status_code,409)

    async def test_retries_and_repeated_days_do_not_duplicate(self):
        await self.configure();nonce=str(uuid4())
        first=await self.sync(client_id=nonce)
        replay=await self.sync(client_id=nonce)
        self.assertEqual(first.json()['imported'],18)
        self.assertTrue(replay.json()['replayed'])
        self.assertEqual((await self.sync()).json()['imported'],0)
        self.assertEqual((await self.sync(day='2026-10-02',client_id=nonce)).status_code,409)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(WearableReading)),18)
            self.assertEqual(await db.scalar(select(func.count()).select_from(WearableImport)),2)

    async def test_disabled_mode_hides_readings_and_preserves_separate_history(self):
        await self.configure();await self.sync()
        self.assertEqual((await self.configure('disabled',version=1)).status_code,200)
        self.assertEqual((await self.read()).json()['items'],[])
        self.assertEqual((await self.sync(version=2)).status_code,409)
        await self.configure(version=2)
        self.assertEqual(len((await self.read()).json()['items']),18)

    async def test_dates_validation_and_pagination(self):
        await self.configure();await self.sync()
        for query in ('2026-02-30','1999-01-01','2100-12-31'):
            self.assertEqual((await self.read(day=query)).status_code,422)
        self.assertEqual((await self.sync(day='2099-01-01')).status_code,422)
        self.assertEqual((await self.sync(patient_id=str(uuid4()))).status_code,422)
        self.assertEqual((await self.read(page=2)).json()['items'],[])

    async def test_provider_failure_does_not_commit_partial_batch(self):
        await self.configure()
        settings=SimpleNamespace(wearable_simulation_enabled=True,wearable_spike_enabled=True,
            spike_application_id=42,spike_hmac_key=SecretStr('not-a-real-key'))
        with patch('app.features.wearable.get_settings',return_value=settings):
            await self.configure('spike',version=1)
            with patch('app.features.wearable.fetch_spike',side_effect=AppError(503,'TEST_FAILURE','Fallo ficticio')):
                self.assertEqual((await self.sync(version=2)).status_code,503)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(WearableReading)),0)
            self.assertEqual(await db.scalar(select(func.count()).select_from(WearableImport)),0)

    async def test_real_and_simulated_sources_never_mix(self):
        from unittest.mock import AsyncMock
        await self.configure();await self.sync()
        start,end=window(date(2026,10,1))
        settings=SimpleNamespace(wearable_simulation_enabled=True,wearable_spike_enabled=True,
            spike_application_id=42,spike_hmac_key=SecretStr('not-a-real-key'))
        with patch('app.features.wearable.get_settings',return_value=settings):
            await self.configure('spike',version=1)
            data=simulate('provider-test',start,end)
            with patch('app.features.wearable.fetch_spike',new=AsyncMock(return_value=data)) as provider:
                self.assertEqual((await self.sync(version=2)).status_code,200)
                self.assertEqual(provider.await_count,1)
            result=(await self.read()).json()
            self.assertTrue(all(row['source']=='spike' and not row['is_simulated'] for row in result['items']))
            self.assertEqual(len(result['items']),18)
            await self.configure(version=2)
        self.assertTrue(all(row['is_simulated'] for row in (await self.read()).json()['items']))


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def payload(self,**changes):
        return {'metric':'heartrate','from_timestamp':'2026-10-01T03:00:00Z',
                'offsets':[0,60000],'durations':[0,0],'values':[72,75],**changes}

    def test_normalization_dedup_and_rejection_of_invalid_lots(self):
        start,end=window(date(2026,10,1))
        self.assertEqual(len(normalize(self.payload(),'heartrate',start,end)),2)
        for changes in ({'values':[True,75]},{'values':[float('nan'),75]}, {'values':[float('inf'),75]},
                        {'values':[{'value':72},75]}, {'values':[72]}, {'offsets':[-1,1]},
                        {'offsets':[0,0]}, {'durations':[0,-1]}, {'metric':'steps'},
                        {'from_timestamp':'2026-10-01T03:00:00'}, {'offsets':[0,86400000]}):
            with self.subTest(changes=changes),self.assertRaises(AppError):
                normalize(self.payload(**changes),'heartrate',start,end)
        with self.assertRaises(AppError):
            normalize(self.payload(values=[101,98],metric='spo2'),'spo2',start,end)

    async def test_hmac_auth_and_timeseries_contract_without_personal_identifiers(self):
        start,end=window(date(2026,10,1));calls=[]
        def handle(request):
            calls.append(request)
            if request.url.path.endswith('/auth/hmac'):
                body=json.loads(request.content)
                self.assertEqual(body,{'application_id':42,'application_user_id':'anonymous-fixture',
                    'signature':hmac.new(b'synthetic-key',b'anonymous-fixture',hashlib.sha256).hexdigest()})
                return httpx.Response(200,json={'access_token':'synthetic-provider-token'})
            self.assertEqual(request.headers['Authorization'],'Bearer synthetic-provider-token')
            self.assertEqual(request.url.path,'/v3/queries/timeseries')
            metric=request.url.params['metric']
            return httpx.Response(200,json=self.payload(metric=metric,values=[72,75] if metric!='steps' else [1,2]))
        settings=SimpleNamespace(wearable_spike_enabled=True,spike_application_id=42,spike_hmac_key=SecretStr('synthetic-key'))
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with patch('app.features.wearable_provider.httpx.AsyncClient',return_value=client):
            rows=await fetch_spike(settings,'anonymous-fixture',start,end)
        self.assertEqual(len(rows),6);self.assertEqual(len(calls),4)

    async def test_http_errors_timeout_and_invalid_data_are_sanitized(self):
        start,end=window(date(2026,10,1))
        settings=SimpleNamespace(wearable_spike_enabled=True,spike_application_id=42,spike_hmac_key=SecretStr('synthetic-key'))
        for status,code in [(401,'SPIKE_ACCESS_REJECTED'),(429,'SPIKE_RATE_LIMIT'),(500,'SPIKE_UNAVAILABLE')]:
            client=httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(status,text='SECRET NOT FOR CLIENT')))
            with patch('app.features.wearable_provider.httpx.AsyncClient',return_value=client),self.assertRaises(AppError) as error:
                await fetch_spike(settings,'anonymous-fixture',start,end)
            self.assertEqual(error.exception.code,code)
            self.assertNotIn('SECRET',error.exception.message)
        def timeout(request):raise httpx.ReadTimeout('SECRET')
        client=httpx.AsyncClient(transport=httpx.MockTransport(timeout))
        with patch('app.features.wearable_provider.httpx.AsyncClient',return_value=client),self.assertRaises(AppError) as error:
            await fetch_spike(settings,'anonymous-fixture',start,end)
        self.assertEqual(error.exception.code,'SPIKE_CONNECTION_FAILED')
