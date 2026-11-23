import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, get_settings
from app.integrations.console_client import ConsoleClient


class ConsoleClientTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.secret = uuid4().hex
        self.settings = get_settings().model_copy(update={
            "console_integration_enabled": True, "console_base_url": "https://mock.invalid",
            "admin_integration_token": SecretStr(self.secret),
        })
        self.enterContext(patch("app.integrations.console_client.get_settings", return_value=self.settings))

    def test_origin(self):
        for origin in ("http://mock.invalid", "https://user:password@mock.invalid",
                       "https://mock.invalid/?key=value", "https://mock.invalid/#fragment"):
            with self.assertRaises(ValidationError) as error:
                Settings(console_base_url=origin)
            self.assertNotIn(origin, str(error.exception))
        self.assertEqual(Settings(console_base_url="https://mock.invalid/").console_base_url, "https://mock.invalid")

    async def test_off_and_incomplete_are_no_ops(self):
        calls = []
        client = ConsoleClient(httpx.MockTransport(lambda request: calls.append(request)))
        for enabled, origin, secret in ((False, "https://mock.invalid", self.secret),
                                         (True, "", self.secret), (True, "https://mock.invalid", "")):
            self.settings.console_integration_enabled = enabled
            self.settings.console_base_url = origin
            self.settings.admin_integration_token = SecretStr(secret)
            await client.create_ticket({"ticket_id": str(uuid4())})
        self.assertEqual(calls, [])

    async def test_created_existing_and_caregiver_upsert(self):
        key = uuid4()
        seen = {}
        requests = []
        def receive(request):
            requests.append(request)
            body = json.loads(request.content)
            created = body["caregiver_id"] not in seen
            seen[body["caregiver_id"]] = body
            return httpx.Response(201 if created else 200, json={"created": created})
        client = ConsoleClient(httpx.MockTransport(receive))
        for created, name in ((True, "Inicial"), (False, "Actualizado")):
            result = await client.put_caregiver(key, {"display_name": name})
            self.assertEqual(result, {"created": created})
            request = requests[-1]
            self.assertEqual(request.method, "PUT")
            self.assertEqual(request.url.path, f"/api/v1/admin/integration/marketplace/caregivers/{key}")
            self.assertEqual(request.headers["Authorization"], "Bearer " + self.secret)
            self.assertEqual(seen, {str(key): {"display_name": name, "caregiver_id": str(key)}})

    async def test_timeout_reuses_payload_and_error_is_sanitized(self):
        requests = []
        def receive(request):
            requests.append(request.content)
            if len(requests) == 1:
                raise httpx.ReadTimeout("synthetic")
            return httpx.Response(409, json={"error": {"code": "TICKET_CLOSED", "message": "private",
                                                       "details": "private", "request_id": "private"}})
        with self.assertLogs("app.integrations.console_client", level="WARNING") as logs:
            result = await ConsoleClient(httpx.MockTransport(receive)).add_reply(
                uuid4(), {"reply_id": str(uuid4()), "body": "private"})
        self.assertEqual(result, {"error": {"code": "TICKET_CLOSED"}})
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0], requests[1])
        for sensitive in ("private", self.secret):
            self.assertNotIn(sensitive, str(logs.output))

    async def test_batches_and_partial_rejections(self):
        batches = []
        def receive(request):
            batches.append(json.loads(request.content)["events"])
            return httpx.Response(202, json={"rejected": [{"code": "OUT_OF_WINDOW"}]})
        client = ConsoleClient(httpx.MockTransport(receive))
        events = [{"event_id": str(uuid4())} for _ in range(501)]
        results = await client.send_events(events)
        self.assertEqual(batches, [events[:500], events[500:]])
        self.assertEqual(results, [{"rejected": [{"code": "OUT_OF_WINDOW"}]}] * 2)
