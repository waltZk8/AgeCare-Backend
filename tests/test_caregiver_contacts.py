import unittest
from uuid import uuid4
import test_shared_care as shared
class ContactTests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(shared.SharedCareTests.setUpClass.__func__)
    asyncSetUp=shared.SharedCareTests.asyncSetUp
    asyncTearDown=shared.SharedCareTests.asyncTearDown
    headers=shared.SharedCareTests.headers
    async def test_only_same_circle_caregiver_phone(self):
        async with self.sessions() as db:
            for role in ('caregiver','family'):
                user=await db.get(type(self.users[role]),self.users[role].id);user.phone='+56912345678'
            await db.commit()
        for role in ('elder','family'):
            r=await self.client.get(self.path+'/caregiver-contacts',headers=self.headers(role));self.assertEqual(r.status_code,200);self.assertEqual(r.json(),{'items':[{'name':'Cuenta ficticia caregiver','phone':'+56912345678'}]});self.assertEqual(r.headers['cache-control'],'private, no-store')
        self.assertIn((await self.client.get(self.path+'/caregiver-contacts',headers=self.headers('outsider'))).status_code,(403,404))
        self.assertIn((await self.client.get(f'/api/v1/patients/{uuid4()}/caregiver-contacts',headers=self.headers('elder'))).status_code,(403,404))
