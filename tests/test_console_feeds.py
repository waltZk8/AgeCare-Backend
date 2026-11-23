from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

import asyncio
import httpx
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.integrations.console_client import ConsoleClient
from app.integrations.console_sync import sync_once
from app.main import app, lifespan
from app.models.console_feed import ConsoleFeedCursor, ConsoleFeedItem

STAMP = "2026-01-01T00:00:00Z"
NEW = "2026-01-02T00:00:00Z"


def news(item_id, status="published", stamp=STAMP):
    return dict(id=item_id, type="news", title="Sample", body="Example",
                status=status, updated_at=stamp, private_extra="omit")


class ConsoleFeedTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite://")
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as conn:
            for table in (ConsoleFeedItem.__table__, ConsoleFeedCursor.__table__):
                await conn.run_sync(table.create)
        self.sessions = async_sessionmaker(self.engine)
        self.settings = get_settings().model_copy(update=dict(
            console_integration_enabled=True, console_base_url="https://test.invalid",
            admin_integration_token=SecretStr("fixture")))
        self.enterContext(patch("app.integrations.console_client.get_settings", return_value=self.settings))
        async def database():
            async with self.sessions() as db:
                yield db
        self.enterContext(patch.dict(app.dependency_overrides, {get_db: database}))
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://app"))
        self.calls = []
        self.pages = {}
        self.extra = {}
        self.console = ConsoleClient(httpx.MockTransport(self.receive))

    def receive(self, request):
        path = request.url.path.split("integration/")[1]
        since = request.url.params.get("since")
        self.calls.append((path, since))
        self.assertEqual(request.headers["authorization"], "Bearer fixture")
        if path == "content":
            self.assertEqual(request.url.params["limit"], "500")
            result = self.pages.get(since, {"items": []})
        else:
            result = self.extra.get(path, {"items": []})
        return httpx.Response(503) if result is None else httpx.Response(200, json=result)

    async def sync(self):
        await sync_once(self.console, self.sessions)

    async def get(self, path):
        return await self.http.get("/api/v1/console-feed/" + path)

    async def test_disabled_or_incomplete_never_opens_session(self):
        for enabled, url in [(False, "https://test.invalid"), (True, "")]:
            self.settings.console_integration_enabled = enabled
            self.settings.console_base_url = url
            sessions = Mock()
            await sync_once(self.console, sessions)
            sessions.assert_not_called()
        self.assertEqual(self.calls, [])

    async def test_auth_required(self):
        for path in ("content", "plans", "legal"):
            self.assertEqual((await self.get(path)).status_code, 401)

    async def test_pages_invalid_items_replay_and_withdrawals(self):
        app.dependency_overrides[get_current_user] = lambda: object()
        self.pages = {None: {"items": [news("1"), {}, news("2")], "next_since": "page2"},
                      "page2": {"items": [news("1", "archived", NEW)]}}
        await self.sync()
        self.assertEqual(self.calls[:2], [("content", None), ("content", "page2")])
        result = (await self.get("content?kind=news")).json()
        self.assertEqual([item["id"] for item in result], ["2"])
        self.assertEqual(result[0]["audio_url"], "")
        self.assertNotIn("private_extra", result[0])
        self.assertEqual((await self.get("content?kind=joke")).json(), [])
        async with self.sessions() as db:
            since = (await db.get(ConsoleFeedCursor, "content")).since
        self.pages[since] = {"items": [news("1", "archived", NEW)]}
        await self.sync()
        async with self.sessions() as db:
            self.assertEqual((await db.get(ConsoleFeedItem, ("content", "1"))).status, "archived")
            self.assertEqual(await db.scalar(select(func.count()).select_from(ConsoleFeedItem)
                                             .where(ConsoleFeedItem.feed == "content")), 2)

    async def test_failure_on_second_page_keeps_prior_cursor_and_cache(self):
        self.pages[None] = {"items": [news("old")]}
        await self.sync()
        async with self.sessions() as db:
            since = (await db.get(ConsoleFeedCursor, "content")).since
        self.pages = {since: {"items": [news("uncommitted", stamp=NEW)], "next_since": "broken"},
                      "broken": None}
        await self.sync()
        async with self.sessions() as db:
            self.assertEqual((await db.get(ConsoleFeedCursor, "content")).since, since)
            self.assertIsNone(await db.get(ConsoleFeedItem, ("content", "uncommitted")))

    async def test_singletons_and_marketplace(self):
        app.dependency_overrides[get_current_user] = lambda: object()
        self.extra = {"plans": {"plan_prices": {"gold": 9000}},
                      "legal/current": {"documents": [dict(document="terms", version="2",
                                                           requires_reacceptance=True)]},
                      "marketplace/caregivers": {"items": [dict(caregiver_id="1", status="suspended", updated_at=NEW)]},
                      "marketplace/products": {"items": [dict(product_id="2", status="archived", updated_at=NEW)]}}
        await self.sync()
        await self.sync()
        self.assertEqual((await self.get("plans")).json(), [{"plan": "gold", "price_clp": 9000}])
        self.assertTrue((await self.get("legal")).json()[0]["requires_reacceptance"])
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(ConsoleFeedItem)), 4)
            self.assertEqual((await db.get(ConsoleFeedItem, ("caregivers", "1"))).status, "suspended")

    async def test_page_cap_resumes_at_next_token(self):
        self.pages = {None if i == 0 else str(i): {"items": [], "next_since": str(i+1)}
                      for i in range(20)}
        await self.sync()
        self.assertEqual(sum(path == "content" for path, _ in self.calls), 20)
        self.calls.clear()
        await self.sync()
        self.assertEqual(self.calls[0], ("content", "20"))

    async def test_lifespan_controls_worker(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with patch("app.main.run_periodically", new=worker):
            self.settings.console_integration_enabled = False
            async with lifespan(app):
                await asyncio.sleep(0)
                self.assertFalse(started.is_set())
            self.settings.console_integration_enabled = True
            async with lifespan(app):
                await asyncio.wait_for(started.wait(), timeout=1)
            self.assertTrue(stopped.is_set())

    async def test_storage_error_rolls_back_cursor_and_items(self):
        self.pages[None] = {"items": [news("original")]}
        await self.sync()
        async with self.sessions.begin() as db:
            cursor = await db.get(ConsoleFeedCursor, "content")
            since, synced_at = cursor.since, cursor.synced_at
            await db.execute(text("""
                CREATE TRIGGER reject_fixture BEFORE UPDATE ON console_feed_cursors
                WHEN NEW.feed = 'content' BEGIN SELECT RAISE(ABORT, 'fixture'); END
            """))
        self.pages[since] = {"items": [news("new", stamp=NEW)]}
        await self.sync()
        async with self.sessions() as db:
            cursor = await db.get(ConsoleFeedCursor, "content")
            self.assertEqual((cursor.since, cursor.synced_at), (since, synced_at))
            self.assertIsNone(await db.get(ConsoleFeedItem, ("content", "new")))
