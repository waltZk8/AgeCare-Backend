import unittest
from types import SimpleNamespace
from unittest.mock import patch

from starlette.requests import Request
from app.core.exceptions import AppError
from app.core.rate_limit import _hits, simple_rate_limit


def request(path, route_path=None):
    return Request({"type": "http", "method": "POST", "path": path,
                    "headers": [], "scheme": "https", "server": ("example.com", 443),
                    "client": ("198.51.100.1", 1234),
                    "route": SimpleNamespace(path=route_path or path)})


class RateLimitIsolationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _hits.clear()

    def tearDown(self):
        _hits.clear()

    async def test_registration_limit_does_not_block_login(self):
        limit = simple_rate_limit(max_requests=1)
        await limit(request("/api/v1/auth/register"))
        with self.assertRaises(AppError):
            await limit(request("/api/v1/auth/register"))
        await limit(request("/api/v1/auth/login"))

    async def test_login_window_cannot_erase_assistant_hourly_limit(self):
        ai = simple_rate_limit(max_requests=1, window_seconds=3600)
        login = simple_rate_limit(max_requests=1, window_seconds=60)
        with patch("app.core.rate_limit.time.monotonic", return_value=1000):
            await ai(request("/assistant"))
        with patch("app.core.rate_limit.time.monotonic", return_value=1100):
            await login(request("/login"))
            with self.assertRaises(AppError):
                await ai(request("/assistant"))

    async def test_patient_ids_share_parametrized_route_limit(self):
        limit = simple_rate_limit(max_requests=1)
        route = "/patients/{patient_id}/assistant/messages"
        await limit(request("/patients/one/assistant/messages", route))
        with self.assertRaises(AppError):
            await limit(request("/patients/two/assistant/messages", route))
