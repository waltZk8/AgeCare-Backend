"""Offline HTTP contract for manual news curation, using synthetic SQLite data."""
import sqlite3
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr, ValidationError
from sqlalchemy import JSON, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.main import app
from app.integrations.gemini_client import suggestions
from app.integrations.news_ingest import ingest
from app.core.config import Settings
from app.core.database import Base, get_db
from app.core.rate_limit import _hits
from app.core.security import create_access_token, hash_password
from app.models.patient import Patient
from app.models.product import RefreshSession
from app.models.user import User
from app.models.enums import RoleType

sqlite3.register_adapter(uuid.UUID, str)

RAW_TABLES = """
CREATE TABLE news_items (
    id TEXT PRIMARY KEY,
    title VARCHAR(160) NOT NULL,
    summary VARCHAR(300) NOT NULL,
    source_name VARCHAR(120) NOT NULL,
    source_url VARCHAR(2048) NOT NULL UNIQUE CHECK (source_url LIKE 'https://%'),
    published_at TIMESTAMP NOT NULL,
    category TEXT NOT NULL CHECK (category IN (
        'ciencia','naturaleza','cultura','comunidad','innovacion','salud_bienestar','otros')),
    locale TEXT NOT NULL DEFAULT 'es',
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','published','rejected')),
    is_test BOOLEAN NOT NULL DEFAULT false,
    provider TEXT NOT NULL DEFAULT 'manual',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    approved_at TIMESTAMP
)
"""
FIXTURE_KEY = "fixture-news-bridge-key-at-least-32-chars"
BRIDGE = "/api/v1/news/bridge/items"
FEED = "/api/v1/content/news"


class NewsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = hash_password("Synthetic123!")

    async def asyncSetUp(self):
        _hits.clear()
        self.original = {key: Patient.__table__.c[key].type for key in ("conditions", "extra")}
        for key in self.original:
            Patient.__table__.c[key].type = JSON()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.execute(text(RAW_TABLES))
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async def database():
            async with self.sessions() as db:
                try:
                    yield db
                except Exception:
                    await db.rollback()
                    raise

        app.dependency_overrides[get_db] = database
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
        self.settings_patch = patch("app.features.news.get_settings", return_value=SimpleNamespace(
            news_bridge_key=SecretStr(FIXTURE_KEY)))
        self.settings_patch.start()
        async with self.sessions() as db:
            self.users = {}
            for role in RoleType:
                session_id = uuid4()
                user = User(id=uuid4(), full_name="Cuenta ficticia " + role.value,
                            email=role.value + "@example.com", password_hash=self.password,
                            profile_role=role, email_verified=True)
                db.add(user)
                db.add(RefreshSession(id=uuid4(), family_id=session_id, user_id=user.id,
                                     token_hash="fixture-hash-" + role.value,
                                     expires_at=datetime.now(timezone.utc) + timedelta(days=1)))
                self.users[role.value] = (user, session_id)
            await db.commit()

    async def asyncTearDown(self):
        self.settings_patch.stop()
        app.dependency_overrides.clear()
        _hits.clear()
        await self.client.aclose()
        await self.engine.dispose()
        for key, value in self.original.items():
            Patient.__table__.c[key].type = value

    def headers(self, role="elder"):
        user, session_id = self.users[role]
        return {"Authorization": "Bearer " + create_access_token(user.id, session_id)}

    def payload(self, **overrides):
        values = dict(title="Una biblioteca abre su jardín comunitario",
                      summary="Vecinos comparten libros y actividades al aire libre.",
                      source_name="Fuente ficticia", source_url="https://example.com/noticia",
                      published_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
                      category="comunidad")
        values.update(overrides)
        return values

    async def create_item(self, **overrides):
        return await self.client.post(BRIDGE, json=self.payload(**overrides),
                                      headers={"X-Agecare-News-Key": FIXTURE_KEY})

    async def transition(self, item_id, status):
        return await self.client.post(f"{BRIDGE}/{item_id}/status", json={"status": status},
                                      headers={"X-Agecare-News-Key": FIXTURE_KEY})

    async def publish(self, **overrides):
        created = await self.create_item(**overrides)
        self.assertEqual(created.status_code, 201, created.text)
        item_id = created.json()["id"]
        for status in ("approved", "published"):
            response = await self.transition(item_id, status)
            self.assertEqual(response.status_code, 200, response.text)
        return item_id

    async def feed(self, **params):
        return await self.client.get(FEED, params=params, headers=self.headers())

    async def test_draft_not_visible(self):
        created = await self.create_item()
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["status"], "draft")
        self.assertEqual((await self.feed()).json()["items"], [])

    async def test_published_visible_with_exact_public_fields(self):
        item_id = await self.publish()
        response = await self.feed()
        self.assertEqual(response.status_code, 200)
        item = response.json()["items"][0]
        self.assertEqual(item["id"], item_id)
        self.assertEqual(set(item), {"id", "title", "summary", "source_name", "source_url", "published_at", "category"})

    async def test_approved_not_visible_and_timestamp_recorded(self):
        item_id = (await self.create_item()).json()["id"]
        self.assertEqual((await self.transition(item_id, "approved")).status_code, 200)
        self.assertEqual((await self.feed()).json()["items"], [])
        listed = await self.client.get(BRIDGE, params={"status": "approved"},
                                       headers={"X-Agecare-News-Key": FIXTURE_KEY})
        self.assertIsNotNone(listed.json()["items"][0]["approved_at"])

    async def test_is_test_never_visible(self):
        await self.publish(is_test=True)
        self.assertEqual((await self.feed()).json()["items"], [])

    async def test_rejected_not_visible(self):
        item_id = await self.publish()
        self.assertEqual((await self.transition(item_id, "rejected")).status_code, 200)
        self.assertEqual((await self.feed()).json()["items"], [])

    async def test_feed_requires_token(self):
        self.assertEqual((await self.client.get(FEED)).status_code, 401)

    async def test_caregiver_and_doctor_forbidden(self):
        for role in ("caregiver", "doctor"):
            with self.subTest(role=role):
                self.assertEqual((await self.client.get(FEED, headers=self.headers(role))).status_code, 403)

    async def test_elder_and_family_allowed(self):
        for role in ("elder", "family"):
            with self.subTest(role=role):
                self.assertEqual((await self.client.get(FEED, headers=self.headers(role))).status_code, 200)

    async def test_limit_bounds(self):
        for limit in (0, 51):
            self.assertEqual((await self.feed(limit=limit)).status_code, 422)
        for limit in (1, 50):
            self.assertEqual((await self.feed(limit=limit)).status_code, 200)

    async def test_order_limit_and_locale(self):
        older = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        await self.publish(source_url="https://example.com/old", published_at=older)
        newest = await self.publish(source_url="https://example.com/new")
        await self.publish(source_url="https://example.com/pt", locale="pt")
        self.assertEqual([i["id"] for i in (await self.feed(limit=1)).json()["items"]], [newest])
        self.assertEqual(len((await self.feed()).json()["items"]), 2)
        self.assertEqual(len((await self.feed(locale="pt")).json()["items"]), 1)

    async def test_bridge_missing_wrong_and_unconfigured_key(self):
        for configured, supplied in ((FIXTURE_KEY, ""), (FIXTURE_KEY, "incorrecta"), ("", FIXTURE_KEY), ("short", "short")):
            with self.subTest(configured=bool(configured), supplied=bool(supplied)), patch(
                "app.features.news.get_settings", return_value=SimpleNamespace(news_bridge_key=SecretStr(configured))
            ):
                headers = {"X-Agecare-News-Key": supplied} if supplied else {}
                responses = [await self.client.get(BRIDGE, headers=headers),
                             await self.client.post(BRIDGE, json=self.payload(), headers=headers),
                             await self.client.post(f"{BRIDGE}/{uuid4()}/status", json={"status": "approved"}, headers=headers)]
                self.assertEqual([r.status_code for r in responses], [401, 401, 401])

    async def test_bridge_lists_drafts_by_default_and_filters_status(self):
        draft = (await self.create_item()).json()["id"]
        await self.publish(source_url="https://example.com/published")
        response = await self.client.get(BRIDGE, headers={"X-Agecare-News-Key": FIXTURE_KEY})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([i["id"] for i in response.json()["items"]], [draft])
        self.assertEqual(response.json()["items"][0]["provider"], "manual")
        invalid = await self.client.get(BRIDGE, params={"status": "bogus"}, headers={"X-Agecare-News-Key": FIXTURE_KEY})
        self.assertEqual(invalid.status_code, 422)

    async def test_invalid_and_repeated_transitions_conflict(self):
        item_id = (await self.create_item()).json()["id"]
        self.assertEqual((await self.transition(item_id, "published")).status_code, 409)
        for target in ("approved", "published", "rejected"):
            self.assertEqual((await self.transition(item_id, target)).status_code, 200)
            self.assertEqual((await self.transition(item_id, target)).status_code, 409)
        self.assertEqual((await self.transition(item_id, "approved")).status_code, 409)

    async def test_draft_and_approved_can_be_rejected(self):
        for intermediate in (None, "approved"):
            item_id = (await self.create_item(source_url=f"https://example.com/{intermediate}")).json()["id"]
            if intermediate:
                self.assertEqual((await self.transition(item_id, intermediate)).status_code, 200)
            self.assertEqual((await self.transition(item_id, "rejected")).status_code, 200)

    async def test_unknown_item_is_404(self):
        self.assertEqual((await self.transition(str(uuid4()), "approved")).status_code, 404)

    async def test_unsafe_urls_rejected(self):
        urls = ["http://example.com/x", "https://localhost/x", "https://localhost./x",
                "https://10.2.3.4/x", "https://169.254.169.254/x", "https://127.0.0.1/x",
                "https://[::1]/x", "https://[fc00::1]/x", "https://[fe80::1]/x",
                "https://user:pass@example.com/x", "https://example.com:8443/x",
                "https://2130706433/x", "https://0x7f000001/x", "https://127.1/x",
                "https://[::ffff:127.0.0.1]/x", "https://example.com\\@10.0.0.1/x"]
        for source_url in urls:
            with self.subTest(source_url=source_url):
                response = await self.create_item(source_url=source_url)
                self.assertEqual(response.status_code, 422, response.text)

    async def test_blocked_words_in_title_and_summary(self):
        for field in ("title", "summary"):
            for value in ("Alarma urgente", "Violencia en la ciudad", "CURA MILAGROSA", "Cura: milagrosa", "Publicidad patrocinada", "Compra ahora con descuento"):
                with self.subTest(field=field, value=value):
                    self.assertEqual((await self.create_item(**{field: value})).status_code, 422)

    async def test_duplicate_canonical_url_conflicts(self):
        created = await self.create_item(source_url="https://EXAMPLE.com:443/a/../noticia#parte")
        self.assertEqual(created.status_code, 201)
        duplicate = await self.create_item(source_url="https://example.com/noticia#otra")
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json()["error"]["code"], "NEWS_DUPLICATE")

    async def test_query_parameters_preserved(self):
        for article in (1, 2):
            self.assertEqual((await self.create_item(source_url=f"https://example.com/?article={article}")).status_code, 201)

    async def test_invalid_lengths_category_date_and_extra_fields(self):
        for values in ({"summary": "x" * 301}, {"title": "x" * 161}, {"source_name": "x" * 121},
                       {"title": " "}, {"category": "politica"}, {"status": "published"},
                       {"provider": "ai"}, {"is_test": "false"}, {"locale": "es; DROP TABLE"},
                       {"published_at": "2020-01-01T00:00:00"},
                       {"published_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}):
            with self.subTest(values=values):
                self.assertEqual((await self.create_item(**values)).status_code, 422)

    async def test_bridge_rate_limit(self):
        for _ in range(30):
            response = await self.client.get(BRIDGE, headers={"X-Agecare-News-Key": FIXTURE_KEY})
            self.assertEqual(response.status_code, 200)
        self.assertEqual((await self.client.get(BRIDGE, headers={"X-Agecare-News-Key": FIXTURE_KEY})).status_code, 429)

    def test_setting_requires_minimum_length_when_configured(self):
        fixtures = dict(_env_file=None, database_url="postgresql+asyncpg://fixture:fixture@localhost/fixture",
                        jwt_secret="synthetic-jwt-secret-at-least-32-characters")
        for key in ("", FIXTURE_KEY):
            self.assertEqual(Settings(**fixtures, news_bridge_key=key).news_bridge_key.get_secret_value(), key)
        with self.assertRaises(ValidationError):
            Settings(**fixtures, news_bridge_key="short")

    def ingest_settings(self, **overrides):
        values = dict(news_ingest_enabled=True, gemini_model="gemini-fixture",
                      gemini_api_key="synthetic-gemini-secret", news_bridge_key=FIXTURE_KEY)
        return Settings(_env_file=None, **(values | overrides))

    def test_ingest_stores_clean_gemini_credentials(self):
        key = "fixture.key~12_3-456"
        for raw in (key, key + " \r\n", f"'{key}'", SecretStr(f' "{key}" ')):
            with self.subTest(raw=raw):
                settings = self.ingest_settings(gemini_api_key=raw, gemini_model=' "gemini-fixture"\n')
                self.assertEqual(settings.gemini_api_key.get_secret_value(), key)
                self.assertEqual(settings.gemini_model, "gemini-fixture")

    def test_ingest_rejects_invalid_keys_without_disclosing_them(self):
        for key in ("", "abcde", "fixture internal space", "fixture@invalid-key", "'fixture-unmatched"):
            with self.subTest(key=key):
                with self.assertRaises(ValidationError) as failure:
                    self.ingest_settings(gemini_api_key=key)
                self.assertIn("GEMINI_API_KEY", str(failure.exception))
                if key:
                    self.assertNotIn(key, str(failure.exception))

    def gemini_transport(self, items, sources=None):
        if sources is None:
            sources = [item["source_url"] for item in items if isinstance(item, dict)]

        def handle(request):
            self.assertEqual(request.headers["x-goog-api-key"], "synthetic-gemini-secret")
            self.assertEqual(str(request.url),
                             "https://generativelanguage.googleapis.com/v1beta/models/gemini-fixture:generateContent")
            body = json.loads(request.content)
            prompt = body["contents"][0]["parts"][0]["text"].lower()
            for exclusion in ("guerra", "muerte", "accidente"):
                self.assertIn(exclusion, prompt)
            self.assertEqual(body["tools"], [{"google_search": {}}])
            self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
            return httpx.Response(200, json={"candidates": [{
                "finishReason": "STOP", "content": {"parts": [{"text": json.dumps(items)}]},
                "groundingMetadata": {"groundingChunks": [{"web": {"uri": uri}} for uri in sources]},
            }]})
        return httpx.MockTransport(handle)

    async def test_ingest_requires_grounded_valid_items_and_deduplicates(self):
        items = [None, self.payload(source_url="https://127.0.0.1/x"),
                 self.payload(source_url="http://example.com/x"), self.payload(title="Alarma urgente"),
                 self.payload(source_url="https://example.com/unverified"), self.payload(),
                 self.payload(source_url="https://EXAMPLE.com:443/noticia#otra")]
        transport = self.gemini_transport(items, [self.payload()["source_url"], "https://127.0.0.1/x"])
        settings = self.ingest_settings(news_ingest_batch_size=10)
        async with self.sessions() as db:
            self.assertEqual(await ingest(db, settings, transport=transport), 1)
            self.assertEqual(await ingest(db, settings, transport=transport), 0)
            row = (await db.execute(text("SELECT status,provider,approved_at FROM news_items"))).one()
            self.assertEqual(tuple(row), ("draft", "gemini", None))
        self.assertEqual((await self.feed()).json()["items"], [])

    async def test_ingest_discards_rescue_after_accident_and_keeps_community_news(self):
        rescue = self.payload(title="Vecinos celebran un reencuentro",
                              summary="Una familia recupera a su perro tras un accidente.",
                              source_url="https://example.com/reencuentro")
        positive = self.payload()
        transport = self.gemini_transport([rescue, positive])
        async with self.sessions() as db:
            self.assertEqual(await ingest(db, self.ingest_settings(news_ingest_batch_size=2),
                                          transport=transport), 1)
            row = (await db.execute(text("SELECT title,status FROM news_items"))).one()
            self.assertEqual(tuple(row), (positive["title"], "draft"))

    async def test_ingest_quota_survives_approval_and_resets_next_day(self):
        def unexpected(request):
            self.fail("No corresponde llamar a Gemini")
        settings = self.ingest_settings(news_ingest_daily_cap=1)
        async with self.sessions() as db:
            self.assertEqual(await ingest(db, settings, transport=self.gemini_transport([self.payload()])), 1)
            async with db.begin():
                await db.execute(text("UPDATE news_items SET status='approved'"))
            self.assertEqual(await ingest(db, settings, transport=httpx.MockTransport(unexpected)), 0)
            async with db.begin():
                await db.execute(text("UPDATE news_items SET created_at='2020-01-01'"))
            items = [self.payload(source_url="https://example.com/new")]
            self.assertEqual(await ingest(db, settings, transport=self.gemini_transport(items)), 1)

    async def test_ingest_disabled_and_safe_configuration_errors(self):
        settings = self.ingest_settings(news_ingest_enabled="", gemini_model="", gemini_api_key="")
        self.assertEqual(await ingest(None, settings), 0)
        with self.assertRaises(ValidationError) as failure:
            self.ingest_settings(gemini_api_key="tiny", gemini_model="../bad")
        self.assertIn("GEMINI_API_KEY", str(failure.exception))
        self.assertIn("GEMINI_MODEL", str(failure.exception))
        self.assertNotIn("tiny", str(failure.exception))

    async def test_competing_ingests_share_one_daily_slot(self):
        # Separate connections both finish their initial quota check before either writes.
        with TemporaryDirectory() as directory:
            engine = create_async_engine(f"sqlite+aiosqlite:///{Path(directory).as_posix()}/news.db")
            try:
                async with engine.begin() as connection:
                    await connection.execute(text(RAW_TABLES))
                sessions = async_sessionmaker(engine)
                barrier = asyncio.Barrier(2)
                async def worker(article):
                    item = self.payload(source_url="https://example.com/" + article)
                    async def handle(request):
                        await asyncio.wait_for(barrier.wait(), timeout=5)
                        return await self.gemini_transport([item]).handle_async_request(request)
                    async with sessions() as db:
                        return await ingest(db, self.ingest_settings(news_ingest_daily_cap=1),
                                            transport=httpx.MockTransport(handle))
                counts = await asyncio.gather(worker("a"), worker("b"))
                self.assertEqual(sorted(counts), [0, 1])
            finally:
                await engine.dispose()

    async def test_ingest_provider_errors_are_redacted(self):
        settings = self.ingest_settings()
        secret = settings.gemini_api_key.get_secret_value()
        def timeout(request):
            raise httpx.ReadTimeout(secret)
        for handler in (timeout, lambda r: httpx.Response(429, text=secret),
                        lambda r: httpx.Response(200, text="malformed " + secret)):
            with self.assertLogs(level="INFO") as logs:
                async with self.sessions() as db:
                    self.assertEqual(await ingest(db, settings, transport=httpx.MockTransport(handler)), 0)
            self.assertNotIn(secret, " ".join(logs.output))
            self.assertIn("Respuesta de Gemini no disponible", " ".join(logs.output))

    async def test_manual_ingest_uses_existing_news_key(self):
        url = "/api/v1/admin/news/ingest"
        self.assertEqual((await self.client.post(url)).status_code, 401)
        transport = self.gemini_transport([self.payload()])
        async def mocked(settings, count, unused_transport):
            return await suggestions(settings, count, transport)
        with patch("app.features.news.get_settings", return_value=self.ingest_settings()), patch(
            "app.integrations.news_ingest.suggestions", side_effect=mocked
        ):
            response = await self.client.post(url, headers={"X-Agecare-News-Key": FIXTURE_KEY})
            self.assertEqual(response.json(), {"created": 1})

    async def test_news_worker_lifespan_cancels_pending_cycle(self):
        from app.main import lifespan

        started, stopped = asyncio.Event(), asyncio.Event()
        async def wait_for_shutdown(settings):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        with patch("app.main.settings", self.ingest_settings()), patch("app.main.configured", return_value=False), patch(
            "app.main.run_news_periodically", side_effect=wait_for_shutdown
        ):
            async with lifespan(app):
                await asyncio.wait_for(started.wait(), timeout=2)
            self.assertTrue(stopped.is_set())
