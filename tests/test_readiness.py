import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from app.main import app


class ReadinessTests(unittest.TestCase):
    def test_ready_requires_successful_database_query(self):
        session = AsyncMock()
        with patch("app.core.database.AsyncSessionLocal") as factory:
            factory.return_value.__aenter__ = AsyncMock(return_value=session)
            factory.return_value.__aexit__ = AsyncMock(return_value=False)
            with TestClient(app) as client:
                response = client.get("/ready")
            self.assertEqual(response.status_code, 200)
            session.execute.assert_awaited_once()

    def test_database_error_returns_503_without_credentials(self):
        with patch("app.core.database.AsyncSessionLocal", side_effect=RuntimeError("private-connection-detail")):
            with TestClient(app) as client:
                response = client.get("/ready")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("private-connection-detail", response.text)
