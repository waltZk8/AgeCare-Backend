import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from fastapi.testclient import TestClient
from app.main import app
from app.core.database import get_db


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.db=SimpleNamespace(execute=AsyncMock(return_value=None))
        async def database(): yield self.db
        app.dependency_overrides[get_db]=database
        self.client=TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()

    def test_ready_uses_the_business_database_dependency(self):
        result=self.client.get('/ready')
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json(),{'status':'ready'})
        self.db.execute.assert_awaited_once()

    def test_database_failure_is_unavailable_without_private_detail(self):
        self.db.execute.side_effect=ConnectionError('private-connection-detail')
        result=self.client.get('/ready')
        self.assertEqual(result.status_code,503)
        self.assertEqual(result.json(),{'status':'database_unavailable'})
        self.assertNotIn('private-connection-detail',result.text)
