"""Batch ingestion shared by the scheduler and the news administration endpoint."""
import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import AsyncSessionLocal
from app.features.news import NewsInput, insert_draft
from app.integrations.gemini_client import FIELDS, suggestions

logger = logging.getLogger(__name__)


async def remaining(db: AsyncSession, cap: int) -> int:
    # CURRENT_TIMESTAMP is also the database default for created_at.
    midnight = ("date_trunc('day', CURRENT_TIMESTAMP, 'UTC')"
                if db.get_bind().dialect.name == "postgresql" else "CURRENT_DATE")
    used = await db.scalar(text(
        "SELECT COUNT(*) FROM news_items WHERE provider='gemini' AND created_at >= " + midnight
    ))
    return max(0, cap - used)


async def ingest(db: AsyncSession, settings: Settings, *, transport=None) -> int:
    if not settings.news_ingest_enabled:
        return 0
    async with db.begin():
        count = min(settings.news_ingest_batch_size, await remaining(db, settings.news_ingest_daily_cap))
    if not count:
        return 0

    items, sources = await suggestions(settings, count, transport)
    drafts = []
    for raw in items:
        if not isinstance(raw, dict) or raw.keys() != set(FIELDS):
            continue
        try:
            # PostgreSQL text requires UTF-8 encodable strings without NUL.
            if any(not isinstance(v, str) or b"\0" in v.encode("utf-8") for v in raw.values()):
                continue
            draft = NewsInput.model_validate(raw)
        except (ValueError, OverflowError):
            continue
        if draft.source_url in sources:
            drafts.append(draft)
    if not drafts:
        return 0

    async with db.begin():
        # Serialize quota checks across workers, after the external request.
        if db.get_bind().dialect.name == "postgresql":
            await db.execute(text("SELECT pg_advisory_xact_lock(197746, 1)"))
        else:
            await db.execute(text("BEGIN IMMEDIATE"))
        slots = await remaining(db, settings.news_ingest_daily_cap)
        created = 0
        for draft in drafts:
            if created >= slots:
                break
            if await insert_draft(db, draft, "gemini") is not None:
                created += 1
    return created


async def run_news_periodically(settings: Settings) -> None:
    while settings.news_ingest_enabled:
        try:
            async with AsyncSessionLocal() as db:
                await ingest(db, settings)
        except Exception:
            logger.warning("No se pudo completar el ciclo de ingesta de noticias")
        await asyncio.sleep(settings.news_ingest_interval_hours * 3600)
