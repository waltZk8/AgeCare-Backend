"""Pull console feeds without holding a database connection during HTTP requests."""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AliasChoices, AwareDatetime, BaseModel, BeforeValidator, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import get_settings
from app.core.database import AsyncSessionLocal
from app.integrations.console_client import configured, console
from app.integrations.console_outbound import send_pending_caregivers
from app.integrations.console_delivery import send_pending
from app.models.console_feed import ConsoleFeedCursor, ConsoleFeedItem

log = logging.getLogger(__name__)
STATES = {
    "content": {"published", "archived", "deleted"},
    "caregivers": {"approved", "suspended"},
    "products": {"published", "archived"},
}


class Page(BaseModel):
    items: list = Field(max_length=500)
    next_since: str | None = None


class Change(BaseModel):
    id: str = Field(min_length=1)
    status: str
    updated_at: AwareDatetime


def secure_url(value):
    """La app solo abre o reproduce direcciones HTTPS."""
    return value if isinstance(value, str) and value.startswith("https://") else None


SecureUrl = Annotated[str | None, BeforeValidator(secure_url)]


class Content(BaseModel):
    kind: Literal["news", "joke"] = Field(validation_alias=AliasChoices("type", "kind"))
    title: str
    body: str
    audio_url: SecureUrl = None
    published_at: AwareDatetime | None = None


class Caregiver(BaseModel):
    display_name: str | None = None
    zone: str | None = None
    specialties: list[str] = []
    languages: list[str] = []


class Product(BaseModel):
    name: str | None = None
    title: str | None = None
    description: str | None = None
    category: str | None = None
    vendor: str | None = None
    price_clp: int | None = Field(default=None, ge=0)
    external_url: SecureUrl = None
    image_url: SecureUrl = None


class Plan(BaseModel):
    plan: str = Field(min_length=1, validation_alias=AliasChoices("plan", "id", "code", "name"))
    # La consola publica sin precio los planes que aún no lo tienen configurado.
    price_clp: int | None = Field(default=None, ge=0, strict=True)
    name: str | None = None
    is_paid: bool | None = None
    billing_unit: str | None = None


class LegalDocument(BaseModel):
    document: str = Field(min_length=1, validation_alias=AliasChoices(
        "doc_type", "document", "type", "kind", "document_type"))
    version: str = Field(min_length=1, validation_alias=AliasChoices("semver", "version"))
    requires_reacceptance: bool = Field(validation_alias=AliasChoices("requires_reacceptance", "requires_reaccept"))
    effective_date: str | None = None
    content_md: str | None = None
    title: str | None = None
    body: str | None = None
    url: str | None = None


def change_row(feed, raw):
    if not isinstance(raw, dict):
        raise ValueError("invalid item")
    id_field = {"caregivers": "caregiver_id", "products": "product_id", "content": "content_id"}[feed]
    item = Change.model_validate({**raw, "id": raw.get("id", raw.get(id_field))})
    if item.status not in STATES[feed]:
        raise ValueError("invalid status")
    payload = item.model_dump(mode="json")
    if item.status in {"approved", "published"}:
        model = {"content": Content, "caregivers": Caregiver, "products": Product}[feed]
        payload.update(model.model_validate(raw).model_dump(mode="json", exclude_none=True))
        if feed == "content":
            payload["content_id"] = item.id
            payload.setdefault("audio_url", "")
    return dict(feed=feed, item_id=item.id, status=item.status,
                updated_at=item.updated_at.astimezone(timezone.utc), payload=payload)


async def read_changes(feed, fetch, since):
    rows = {}
    visited = {since}
    try:
        latest = datetime.fromisoformat(since) if since else None
        if latest and latest.tzinfo is None:
            latest = None
    except ValueError:
        latest = None  # Continuation tokens may be opaque.
    for _ in range(20):
        raw = await fetch(since)
        if raw is None:
            return None
        page = Page.model_validate(raw)
        for item in page.items:
            try:
                row = change_row(feed, item)
            except ValueError:
                continue
            key = row["item_id"]
            stamp = row["updated_at"]
            if key not in rows or stamp >= rows[key]["updated_at"]:
                rows[key] = row
            latest = stamp if latest is None else max(latest, stamp)
        if not page.next_since:
            return list(rows.values()), latest.isoformat() if latest else since
        since = page.next_since
        if since in visited:
            raise ValueError("repeated pagination cursor")
        visited.add(since)
    return list(rows.values()), since


def snapshot(feed, raw):
    key = "plans" if feed == "plans" else "documents"
    entries = raw
    if isinstance(raw, dict):
        entries = raw.get(key, raw.get("items"))
        if feed == "plans" and entries is None:
            entries = raw.get("plan_prices")
        if feed == "plans" and isinstance(entries, dict):
            entries = [dict(plan=k, price_clp=v) for k, v in entries.items()]
    if not isinstance(entries, list):
        raise ValueError("invalid snapshot")
    visible = []
    invalid = 0
    model = Plan if feed == "plans" else LegalDocument
    for entry in entries:
        if isinstance(entry, dict) and entry.get("status", "vigente") not in {"published", "approved", "vigente"}:
            continue
        try:
            visible.append(model.model_validate(entry).model_dump(exclude_none=True))
        except ValidationError:
            invalid += 1
    if invalid and not visible:
        raise ValueError("unreadable snapshot")
    now = datetime.now(timezone.utc)
    return [dict(feed=feed, item_id="current", updated_at=now,
                 status="vigente", payload={key: visible})], None


async def sync_feed(feed, fetch, sessions):
    async with sessions() as db:
        cursor = await db.get(ConsoleFeedCursor, feed)
        since = cursor.since if cursor else None
        previous_sync = cursor.synced_at if cursor else None
    if feed in STATES:
        result = await read_changes(feed, fetch, since)
    else:
        raw = await fetch()
        result = snapshot(feed, raw) if raw is not None else None
    if result is None:
        return
    rows, next_since = result
    now = datetime.now(timezone.utc)
    async with sessions.begin() as db:
        # Serialize concurrent workers per feed and discard superseded downloads.
        created = await db.scalar(insert(ConsoleFeedCursor).values(feed=feed, synced_at=now)
                                  .on_conflict_do_nothing().returning(ConsoleFeedCursor.feed))
        cursor = await db.scalar(select(ConsoleFeedCursor).where(
            ConsoleFeedCursor.feed == feed).with_for_update())
        if created is None and cursor.synced_at != previous_sync:
            return
        for offset in range(0, len(rows), 500):
            stmt = insert(ConsoleFeedItem).values(rows[offset:offset + 500])
            await db.execute(stmt.on_conflict_do_update(
                index_elements=["feed", "item_id"],
                set_={k: stmt.excluded[k] for k in ("updated_at", "payload", "status")},
                where=ConsoleFeedItem.updated_at <= stmt.excluded.updated_at,
            ))
        cursor.since = next_since
        cursor.synced_at = now


async def sync_once(client=console, sessions=AsyncSessionLocal):
    if not configured():
        return
    for feed, fetch in (("content", client.get_content), ("caregivers", client.get_caregivers),
                        ("products", client.get_products), ("legal", client.get_legal_current),
                        ("plans", client.get_plans)):
        try:
            await sync_feed(feed, fetch, sessions)
        except Exception:
            log.warning("Console feed sync failed (%s)", feed)
    await send_pending(sessions=sessions)


async def run_periodically():
    while True:
        await sync_once()
        try:
            await send_pending_caregivers()
        except Exception:
            log.warning("Console caregiver retry failed")
        await asyncio.sleep(get_settings().console_sync_interval_seconds)
