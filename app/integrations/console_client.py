"""Best-effort outbound delivery. Only fixed status information may reach the log."""
import asyncio
import logging
from uuid import UUID

import httpx

from app.core.config import get_settings

log = logging.getLogger(__name__)


class ConsoleResult(dict):
    """Compatible dictionary with transport status kept outside the wire body."""
    def __init__(self, body, status):
        super().__init__(body)
        self.http_status = status


def configured():
    settings = get_settings()
    if not settings.console_integration_enabled:
        return False
    if not settings.console_base_url or not settings.admin_integration_token.get_secret_value().strip():
        log.warning("Console integration is enabled but incomplete")
        return False
    return True


class ConsoleClient:
    def __init__(self, transport=None):
        self.transport = transport

    async def _request(self, method, path, payload, success, params=None):
        if not configured():
            return None
        settings = get_settings()
        base = settings.console_base_url + "/api/v1/admin/integration/"
        token = settings.admin_integration_token.get_secret_value()
        try:
            async with httpx.AsyncClient(
                base_url=base, transport=self.transport, trust_env=False, follow_redirects=False,
                timeout=httpx.Timeout(2.0), headers={"Authorization": "Bearer " + token},
            ) as client:
                for attempt in range(2):
                    try:
                        async with asyncio.timeout(3):
                            response = await client.request(method, path, json=payload, params=params)
                    except (httpx.TransportError, TimeoutError):
                        if attempt == 0:
                            continue
                        log.warning("Console delivery unavailable")
                        return None
                    if attempt == 0 and response.status_code in (502, 503, 504):
                        continue
                    if response.status_code in success:
                        body = response.json()
                        if method == "GET":
                            return body if isinstance(body, (dict, list)) else None
                        return ConsoleResult(body, response.status_code) if isinstance(body, dict) else None
                    # The remote error envelope may contain personal information.
                    # Never copy its message, details or request identifiers to logs.
                    log.warning("Console rejected delivery (HTTP %d)", response.status_code)
                    if method == "GET":
                        return None
                    try:
                        envelope = response.json()
                    except ValueError:
                        envelope = {}
                    error = envelope.get("error") if isinstance(envelope, dict) else None
                    if isinstance(error, dict) and isinstance(error.get("code"), str):
                        return ConsoleResult({"error": {"code": error["code"]}}, response.status_code)
                    return ConsoleResult({"error": {"code": "REMOTE_ERROR"}}, response.status_code)
        except Exception:
            log.warning("Console delivery failed")
        return None

    async def _page(self, path, since):
        params = {"limit": 500}
        if since is not None:
            params["since"] = since
        return await self._request("GET", path, None, (200,), params)

    async def get_content(self, since=None):
        return await self._page("content", since)

    async def get_caregivers(self, since=None):
        return await self._page("marketplace/caregivers", since)

    async def get_products(self, since=None):
        return await self._page("marketplace/products", since)

    async def get_legal_current(self):
        return await self._request("GET", "legal/current", None, (200,))

    async def get_plans(self):
        return await self._request("GET", "plans", None, (200,))

    async def send_events(self, events):
        results = []
        for offset in range(0, len(events), 500):
            results.append(await self._request("POST", "events", {"events": events[offset:offset + 500]}, (202,)))
        return results

    async def create_ticket(self, payload):
        return await self._request("POST", "tickets", payload, (200, 201))

    async def add_reply(self, ticket_id: UUID, payload):
        return await self._request("POST", f"tickets/{ticket_id}/replies", payload, (200, 201))

    async def send_csat(self, ticket_id: UUID, payload):
        return await self._request("POST", f"tickets/{ticket_id}/csat", payload, (200,))

    async def send_report(self, payload):
        return await self._request("POST", "moderation/reports", payload, (200, 201))

    async def put_caregiver(self, caregiver_id: UUID, payload):
        return await self._request("PUT", f"marketplace/caregivers/{caregiver_id}",
                                   {**payload, "caregiver_id": str(caregiver_id)}, (200, 201))


console = ConsoleClient()
