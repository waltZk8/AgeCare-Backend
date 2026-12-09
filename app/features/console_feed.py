from typing import Literal

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import forbidden
from app.models.enums import RoleType
from app.integrations.console_client import configured
from app.models.console_feed import ConsoleFeedItem

router = APIRouter(prefix="/console-feed", dependencies=[Depends(get_current_user)])


@router.get("/content")
async def content(kind: Literal["joke", "news"] | None = None, db: AsyncSession = Depends(get_db)):
    if not configured():
        return []
    stmt = select(ConsoleFeedItem.payload).where(
        ConsoleFeedItem.feed == "content", ConsoleFeedItem.status == "published")
    if kind:
        stmt = stmt.where(ConsoleFeedItem.payload["kind"].as_string() == kind)
    return list(await db.scalars(stmt.order_by(ConsoleFeedItem.updated_at.desc(), ConsoleFeedItem.item_id)))


async def current(db, feed, key):
    if configured():
        row = await db.get(ConsoleFeedItem, (feed, "current"))
        if row and row.status == "vigente":
            return row.payload[key]
    return []


@router.get("/products")
async def products(db: AsyncSession = Depends(get_db), user=Depends(get_current_user)):
    if user.profile_role != RoleType.FAMILY:
        raise forbidden("El catálogo de artículos está disponible para Familia.")
    if not configured():
        return []
    stmt = select(ConsoleFeedItem.payload).where(
        ConsoleFeedItem.feed == "products", ConsoleFeedItem.status == "published")
    return list(await db.scalars(stmt.order_by(ConsoleFeedItem.updated_at.desc(), ConsoleFeedItem.item_id)))


@router.get("/plans")
async def plans(db: AsyncSession = Depends(get_db)):
    return await current(db, "plans", "plans")


@router.get("/legal")
async def legal(db: AsyncSession = Depends(get_db)):
    return await current(db, "legal", "documents")
