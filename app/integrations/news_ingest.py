"""Batch ingestion shared by the scheduler and the news administration endpoint."""
from collections import Counter
from typing import NamedTuple
from itertools import zip_longest
from urllib.parse import urlsplit
import asyncio
import logging
import random

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import AsyncSessionLocal
from app.features.news import NewsInput, editorial_blocked, insert_draft, transition_status, valid_emoji
from app.integrations.gemini_client import classify_with_status
from app.integrations.rss_client import fetch_feed, fetch_og_image

logger = logging.getLogger(__name__)
CANDIDATES = 15
CANDIDATE_POOL = 45


async def remaining(db: AsyncSession, cap: int) -> int:
    # CURRENT_TIMESTAMP is also the database default for created_at.
    midnight = ("date_trunc('day', CURRENT_TIMESTAMP, 'UTC')"
                if db.get_bind().dialect.name == "postgresql" else "CURRENT_DATE")
    used = await db.scalar(text(
        "SELECT COUNT(*) FROM news_items WHERE provider='gemini' AND created_at >= " + midnight
    ))
    return max(0, cap - used)


class CycleResult(NamedTuple):
    created: int
    transient: bool = False


async def ingest(db: AsyncSession, settings: Settings, *, transport=None) -> int:
    return (await _ingest_cycle(db, settings, transport=transport)).created


async def _ingest_cycle(db: AsyncSession, settings: Settings, *, transport=None) -> CycleResult:
    if not settings.news_ingest_enabled:
        return CycleResult(0)
    async with db.begin():
        count = min(settings.news_ingest_batch_size, await remaining(db, settings.news_ingest_daily_cap))
    if not count:
        return CycleResult(0)

    feeds = await asyncio.gather(*(fetch_feed(url, transport) for url in settings.news_rss_feeds.split(",")))
    # Interleave sources so a prolific publisher cannot consume the whole batch.
    by_url = {}
    for group in zip_longest(*feeds):
        for item in group:
            if item:
                by_url.setdefault(item["source_url"], item)
    candidates = []
    urls = list(by_url)
    async with db.begin():
        for offset in range(0, len(urls), 400):
            chunk = urls[offset:offset + 400]
            seen = set(await db.scalars(text("SELECT source_url FROM news_items WHERE source_url IN :urls")
                                        .bindparams(bindparam("urls", expanding=True)), {"urls": chunk}))
            candidates.extend(by_url[url] for url in chunk if url not in seen)
            if len(candidates) >= CANDIDATE_POOL:
                break
    # Rejected articles are not stored. Sampling keeps them from taking every slot in each cycle.
    candidates = candidates[:CANDIDATE_POOL]
    if len(candidates) > CANDIDATES:
        candidates = [candidates[i] for i in sorted(random.sample(range(len(candidates)), CANDIDATES))]
    if not candidates:
        return CycleResult(0)
    original_count = len(candidates)
    candidates = [item for item in candidates if not editorial_blocked(item["title"])
                  and not editorial_blocked(item["description"])]
    numbered = [dict(index=i, title=item["title"], description=item["description"])
                for i, item in enumerate(candidates)]
    decisions = []
    if numbered:
        result = await classify_with_status(settings, numbered, transport)
        if result.transient:
            return CycleResult(0, transient=True)
        decisions = result.items
    indexed = [row for row in decisions if isinstance(row, dict) and type(row.get("index")) is int
               and 0 <= row["index"] < len(candidates)]
    frequency = Counter(row["index"] for row in indexed)
    accepted = []
    for row in indexed:
        index = row["index"]
        if frequency[index] != 1 or row.get("include") is not True:
            continue
        positivity = row.get("positivity")
        if type(positivity) is not int or not 1 <= positivity <= 5:
            continue
        item = candidates[index]
        try:
            draft = NewsInput(title=row["title_es"], summary=row["summary_es"], category=row["category"],
                              source_name=item["source_name"], source_url=item["source_url"],
                              published_at=item["published_at"], image_url=item["image_url"],
                              image_credit=item["image_credit"], emoji=row.get("emoji"))
            if any(b"\0" in value.encode("utf-8") for value in draft.model_dump().values()
                   if isinstance(value, str)):
                continue
        except (ValueError, KeyError, OverflowError):
            continue
        accepted.append((draft, settings.news_auto_publish and positivity >= 4))

    pending = [draft for draft, _ in accepted[:count] if not draft.image_url][:8]
    for draft, image in zip(pending, await article_images([draft.source_url for draft in pending], transport)):
        draft.image_url = image

    published = 0
    created = 0

    async with db.begin():
        # Serialize quota checks across workers, after the external request.
        if db.get_bind().dialect.name == "postgresql":
            await db.execute(text("SELECT pg_advisory_xact_lock(197746, 1)"))
        else:
            await db.execute(text("BEGIN IMMEDIATE"))
        slots = min(count, await remaining(db, settings.news_ingest_daily_cap))
        for draft, auto_publish in accepted:
            if created >= slots:
                break
            item_id = await insert_draft(db, draft, "gemini")
            if item_id is None:
                continue
            if auto_publish:
                await transition_status(db, item_id, "approved")
                await transition_status(db, item_id, "published")
                published += 1
            created += 1
    logger.info("Noticias publicadas=%d borradores=%d descartadas=%d",
                published, created - published, original_count - len(accepted))
    return CycleResult(created)


async def article_images(urls, transport):
    semaphore = asyncio.Semaphore(3)

    async def lookup(url):
        async with semaphore:
            return await fetch_og_image(url, transport)

    return await asyncio.gather(*(lookup(url) for url in urls))


async def backfill_published(db: AsyncSession, settings: Settings, *, transport=None):
    async with db.begin():
        rows = (await db.execute(text(
            "SELECT id,title,summary,source_name,source_url,image_url,emoji FROM news_items "
            "WHERE status='published' AND is_test=false AND (image_url IS NULL OR emoji IS NULL) "
            "ORDER BY published_at DESC,id DESC LIMIT 20"
        ))).mappings().all()
    missing_images = [row for row in rows if row["image_url"] is None]
    images = dict(zip((row["id"] for row in missing_images), await article_images(
        [row["source_url"] for row in missing_images], transport)))
    # Older publications may have an inline RSS photo but no social metadata.
    unresolved = {row["source_url"]: row["id"] for row in missing_images if not images[row["id"]]}
    credits = {}
    if unresolved:
        hosts = {urlsplit(url).hostname for url in unresolved}
        for feed in settings.news_rss_feeds.split(","):
            if urlsplit(feed).hostname not in hosts:
                continue
            for item in await fetch_feed(feed, transport):
                item_id = unresolved.get(item["source_url"])
                if item_id is not None and item["image_url"] and not images[item_id]:
                    images[item_id] = item["image_url"]
                    credits[item_id] = item["image_credit"]
    missing_emoji = [row for row in rows if row["emoji"] is None]
    emojis = {}
    if missing_emoji and settings.gemini_api_key.get_secret_value():
        numbered = [dict(index=i, title=row["title"], description=row["summary"])
                    for i, row in enumerate(missing_emoji)]
        result = await classify_with_status(settings, numbered, transport)
        decisions = [row for row in result.items if isinstance(row, dict) and type(row.get("index")) is int
                     and 0 <= row["index"] < len(numbered)]
        counts = Counter(row["index"] for row in decisions)
        for decision in decisions:
            index = decision["index"]
            if counts[index] == 1 and decision.get("include") is True:
                emojis[missing_emoji[index]["id"]] = valid_emoji(decision.get("emoji"))
    updated = 0
    async with db.begin():
        for row in rows:
            image, emoji = images.get(row["id"]), emojis.get(row["id"])
            if not (image or emoji):
                continue
            changed = await db.execute(text(
                "UPDATE news_items SET image_credit=CASE WHEN image_url IS NULL AND :has_image "
                "THEN COALESCE(image_credit,:credit) ELSE image_credit END, "
                "image_url=COALESCE(image_url,:image), emoji=COALESCE(emoji,:emoji) "
                "WHERE id=:id AND status='published' AND is_test=false "
                "AND ((image_url IS NULL AND :has_image) OR (emoji IS NULL AND :has_emoji)) RETURNING id"
            ), dict(id=row["id"], image=image, emoji=emoji, credit=credits.get(row["id"]) or f"Imagen: {row['source_name']}"[:160],
                    has_image=bool(image), has_emoji=bool(emoji)))
            updated += changed.scalar_one_or_none() is not None
    return {"examined": len(rows), "updated": updated}


async def run_news_periodically(settings: Settings) -> None:
    retries = 0
    while settings.news_ingest_enabled:
        delay = settings.news_ingest_interval_hours * 3600
        try:
            async with AsyncSessionLocal() as db:
                result = await _ingest_cycle(db, settings)
            if result.transient and retries < 6:
                retries += 1
                delay = 600
            else:
                retries = 0
        except Exception:
            retries = 0
            logger.warning("No se pudo completar el ciclo de ingesta de noticias")
        await asyncio.sleep(delay)
