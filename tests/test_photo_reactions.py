import unittest
from uuid import uuid4
from sqlalchemy import select,func
from app.models.shared_care import CirclePhoto
from app.models.photo_reaction import PhotoReaction
import test_shared_care as shared

class PhotoReactionTests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(shared.SharedCareTests.setUpClass.__func__)
    asyncSetUp=shared.SharedCareTests.asyncSetUp
    asyncTearDown=shared.SharedCareTests.asyncTearDown
    headers=shared.SharedCareTests.headers
    async def photo(self,category='general'):
        async with self.sessions() as db:
            row=CirclePhoto(patient_id=self.patient.id,author_id=self.users['family'].id,caption='Recuerdo ficticio',image=shared.picture(),category=category)
            db.add(row); await db.commit(); return row.id
    async def test_idempotent_reversible_heart_visible_to_family(self):
        photo=await self.photo(); path=self.path+f'/photos/{photo}/reaction'
        for active in (True,True,False,False,True):
            r=await self.client.put(path,headers=self.headers('elder'),json={'active':active}); self.assertEqual(r.status_code,200,r.text)
            view=await self.client.get(self.path+'/photos',headers=self.headers('family'))
            self.assertEqual(view.json()['items'][0]['heart_count'],int(active))
        async with self.sessions() as db:self.assertEqual(await db.scalar(select(func.count()).select_from(PhotoReaction)),1)
    async def test_roles_cross_circle_and_clinical_denied(self):
        photo=await self.photo(); path=self.path+f'/photos/{photo}/reaction'
        for role in ('family','caregiver','doctor','outsider'):
            r=await self.client.put(path,headers=self.headers(role),json={'active':True});self.assertIn(r.status_code,(403,404),r.text)
        self.assertIn((await self.client.put(f'/api/v1/patients/{uuid4()}/photos/{photo}/reaction',headers=self.headers('elder'),json={'active':True})).status_code,(403,404))
        clinical=await self.photo('clinical')
        self.assertEqual((await self.client.put(self.path+f'/photos/{clinical}/reaction',headers=self.headers('elder'),json={'active':True})).status_code,404)
        self.assertEqual((await self.client.put(path,headers=self.headers('elder'),json={'active':'yes'})).status_code,422)
