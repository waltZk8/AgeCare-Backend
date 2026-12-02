import unittest
from datetime import datetime,timezone
from uuid import uuid4
from sqlalchemy import select
import test_medications as shared
from app.models.care_note import CareNote
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.enums import RoleType

class CareNoteTests(unittest.IsolatedAsyncioTestCase):
    password='synthetic-fixture-not-used-for-login'
    asyncSetUp=shared.MedicationTests.asyncSetUp
    asyncTearDown=shared.MedicationTests.asyncTearDown
    headers=shared.MedicationTests.headers
    def data(self,**changes):
        result={'kind':'incident','incident_type':'Care observation','body':'Synthetic short note','client_id':str(uuid4()),'occurred_at':'2026-11-05T09:00:00-03:00'}
        result.update(changes);return result
    async def post(self,data,role='family'):
        return await self.client.post(self.path+'/care-notes',json=data,headers=self.headers(role))
    async def test_staff_record_author_and_retries_do_not_duplicate(self):
        for role in ('family','caregiver','doctor'):
            payload=self.data();first=await self.post(payload,role);second=await self.post(payload,role)
            self.assertEqual(first.status_code,201,first.text);self.assertEqual(first.json(),second.json())
            self.assertEqual(first.json()['author_id'],str(self.users[role].id))
            changed=await self.post(payload|{'body':'Changed'},role);self.assertEqual(changed.status_code,409)
        async with self.sessions() as db:self.assertEqual(len(list(await db.scalars(select(CareNote)))),3)
    async def test_handover_and_incidents_filter_with_utc_dates(self):
        await self.post(self.data())
        note=self.data(kind='handover',incident_type=None,body='Synthetic handover')
        response=await self.post(note);self.assertEqual(response.status_code,201,response.text)
        self.assertEqual(datetime.fromisoformat(response.json()['occurred_at']),datetime(2026,11,5,12,tzinfo=timezone.utc))
        listed=await self.client.get(self.path+'/care-notes?kind=handover',headers=self.headers('doctor'))
        self.assertEqual(listed.status_code,200);self.assertEqual(listed.headers['cache-control'],'private, no-store')
        self.assertEqual([r['body'] for r in listed.json()['items']],['Synthetic handover'])
    async def test_circle_access_and_elder_cannot_manage(self):
        for role in ('elder','outsider'):
            self.assertEqual((await self.post(self.data(),role)).status_code,403)
            self.assertEqual((await self.client.get(self.path+'/care-notes',headers=self.headers(role))).status_code,403)
        other=uuid4()
        async with self.sessions() as db:
            db.add(Patient(id=other,full_name='Other synthetic circle',birth_date=self.patient.birth_date,conditions=[]));await db.flush()
            db.add(PatientMember(patient_id=other,user_id=self.users['outsider'].id,role=RoleType.FAMILY));await db.commit()
        await self.post(self.data())
        own=await self.client.get(f'/api/v1/patients/{other}/care-notes',headers=self.headers('outsider'))
        self.assertEqual(own.status_code,200);self.assertEqual(own.json()['items'],[])
    async def test_invalid_type_naive_date_and_spoofed_author_are_rejected(self):
        for changes in ({'incident_type':None},{'kind':'handover'}, {'occurred_at':'2026-11-05T12:00:00'},
                        {'body':' '},{'body':'x'*1201},{'author_id':str(self.users['doctor'].id)}):
            result=await self.post(self.data(**changes));self.assertEqual(result.status_code,422,result.text)
