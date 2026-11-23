"""Positive news with mandatory editorial approval and offline source URL validation."""
from datetime import datetime, timezone
from hmac import compare_digest
from ipaddress import ip_address
import re
from typing import Literal
import unicodedata
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter, field_validator
from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found, unauthorized
from app.core.rate_limit import simple_rate_limit
from app.models.enums import RoleType
from app.models.user import User

router = APIRouter(tags=["news"])
NewsStatus = Literal["draft", "approved", "published", "rejected"]
Category = Literal["ciencia", "naturaleza", "cultura", "comunidad", "innovacion", "salud_bienestar", "otros"]
LOCALE_PATTERN = r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$"
_url_adapter = TypeAdapter(HttpUrl)
# Editorial heuristic only: human approval remains mandatory. Fold accents,
# case and punctuation so simple typographic variations do not bypass it.
_blocked = re.compile(
    r"\b(alarma\w*|aterrador\w*|terror\w*|catastrof\w*|panico|urgente|"
    r"violencia|violent\w*|asesin\w*|homicid\w*|masacre\w*|guerra\w*|"
    r"atentado\w*|muerte\w*|muerto\w*|suicid\w*|"
    r"tragedias?|accidentes?|incendios?|terremotos?|inundacion(?:es)?|"
    r"epidemias?|pandemias?|secuestros?|robos?|crimen(?:es)?|ataques?|"
    r"victimas?|fallecid\w*|naufragios?|bombardeos?|disparos|corrupcion|"
    r"cura milagrosa|curacion milagrosa|remedio milagroso|"
    r"publicidad|patrocinad\w*|compra ahora|compre ahora|oferta\w*|"
    r"descuento\w*|promocion\w*|gratis)\b"
)


def canonical_source_url(value: str) -> str:
    """Normalize HTTPS host/default port/path and discard fragments, offline.

    Query parameters are preserved: removing/reordering them could merge
    different articles. Direct SQL writers must use this same canonicalizer.
    This does NOT establish DNS reachability, source truth or SSRF safety for
    a future fetcher, which must validate DNS and every redirect separately.
    """
    if any(ord(char) < 33 or ord(char) == 127 for char in value) or "\\" in value:
        raise ValueError("URL no válida")
    url = _url_adapter.validate_python(value)
    if url.scheme != "https" or url.username is not None or url.password is not None or url.port != 443:
        raise ValueError("Usa HTTPS sin credenciales y con puerto 443")
    host = (url.host or "").strip("[]").rstrip(".").lower()
    try:
        address = ip_address(host)
    except ValueError:
        if ("." not in host or host == "localhost" or
                host.endswith((".localhost", ".local", ".internal", ".test", ".invalid")) or
                not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                        for label in host.split("."))):
            raise ValueError("La URL debe identificar un host público")
    else:
        if not address.is_global or (getattr(address, "ipv4_mapped", None) is not None
                                     and not address.ipv4_mapped.is_global):
            raise ValueError("No se permiten direcciones IP internas o reservadas")
        host = f"[{address.compressed}]" if address.version == 6 else str(address)
    parts = urlsplit(str(url))
    return urlunsplit(("https", host, parts.path or "/", parts.query, ""))


class NewsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=160)
    summary: str = Field(min_length=1, max_length=300)
    source_name: str = Field(min_length=1, max_length=120)
    source_url: str = Field(min_length=1, max_length=2048)
    published_at: datetime
    category: Category
    locale: str = Field(default="es", min_length=2, max_length=35, pattern=LOCALE_PATTERN)
    is_test: bool = Field(default=False, strict=True)

    @field_validator("source_url")
    @classmethod
    def validate_url(cls, value):
        canonical = canonical_source_url(value)
        if len(canonical) > 2048:
            raise ValueError("URL demasiado larga")
        return canonical

    @field_validator("published_at")
    @classmethod
    def validate_date(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("La fecha debe incluir zona horaria")
        value = value.astimezone(timezone.utc)
        if value > datetime.now(timezone.utc):
            raise ValueError("La fecha no puede ser futura")
        return value

    @field_validator("title", "summary")
    @classmethod
    def validate_editorial_text(cls, value):
        folded = "".join(char for char in unicodedata.normalize("NFKD", value.casefold())
                         if not unicodedata.combining(char))
        folded = re.sub(r"[^a-z0-9]+", " ", folded)
        if _blocked.search(folded):
            raise ValueError("El contenido requiere revisión editorial: palabras bloqueadas")
        return value


class StatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: NewsStatus


class NewsOutput(BaseModel):
    id: UUID
    title: str
    summary: str
    source_name: str
    source_url: str
    published_at: datetime
    category: Category


class NewsFeed(BaseModel):
    items: list[NewsOutput]


def require_news_key(x_agecare_news_key: str = Header(default="")):
    key = get_settings().news_bridge_key.get_secret_value()
    if len(key) < 32 or not compare_digest(key.encode(), x_agecare_news_key.encode()):
        raise unauthorized()


@router.get("/content/news", response_model=NewsFeed)
async def news_feed(
    limit: int = Query(default=20, ge=1, le=50),
    locale: str = Query(default="es", min_length=2, max_length=35, pattern=LOCALE_PATTERN),
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    if user.profile_role not in (RoleType.ELDER, RoleType.FAMILY):
        raise forbidden("Tu perfil no permite acceder a las noticias.")
    rows = await db.execute(text(
        "SELECT id,title,summary,source_name,source_url,published_at,category FROM news_items "
        "WHERE status='published' AND is_test=false AND locale=:locale "
        "ORDER BY published_at DESC,id DESC LIMIT :limit"
    ), dict(locale=locale, limit=limit))
    return {"items": [dict(row) for row in rows.mappings()]}


bridge = APIRouter(prefix="/news/bridge", dependencies=[
    Depends(simple_rate_limit(30, 60)), Depends(require_news_key),
])


async def insert_draft(db: AsyncSession, payload: NewsInput, provider: Literal["manual", "gemini"]):
    item_id = uuid4()
    result = await db.execute(text(
        "INSERT INTO news_items "
        "(id,title,summary,source_name,source_url,published_at,category,locale,is_test,status,provider) "
        "VALUES (:id,:title,:summary,:source_name,:source_url,:published_at,:category,:locale,:is_test,'draft',:provider) "
        "ON CONFLICT (source_url) DO NOTHING RETURNING id"
    ).bindparams(bindparam("published_at", type_=DateTime(timezone=True))),
        dict(id=item_id, provider=provider, **payload.model_dump()))
    return item_id if result.scalar_one_or_none() is not None else None


@bridge.post("/items", status_code=201)
async def create_item(payload: NewsInput, db: AsyncSession = Depends(get_db)):
    item_id = await insert_draft(db, payload, "manual")
    if item_id is None:
        raise AppError(409, "NEWS_DUPLICATE", "Esta fuente ya tiene una noticia registrada.")
    await db.commit()
    return {"id": item_id, "status": "draft"}


@bridge.post("/items/{item_id}/status")
async def change_status(item_id: UUID, payload: StatusInput, db: AsyncSession = Depends(get_db)):
    # Conditional UPDATE is atomic under PostgreSQL READ COMMITTED: competing
    # requests recheck the current state after the other writer commits.
    result = await db.execute(text(
        "UPDATE news_items SET status=:status, "
        "approved_at=CASE WHEN :status='approved' THEN CURRENT_TIMESTAMP ELSE approved_at END "
        "WHERE id=:id AND ((status='draft' AND :status IN ('approved','rejected')) "
        "OR (status='approved' AND :status IN ('published','rejected')) "
        "OR (status='published' AND :status='rejected')) RETURNING id"
    ), dict(id=item_id, status=payload.status))
    if result.scalar_one_or_none() is None:
        exists = await db.scalar(text("SELECT id FROM news_items WHERE id=:id"), dict(id=item_id))
        if exists is None:
            raise not_found()
        raise AppError(409, "NEWS_INVALID_TRANSITION", "La transición no corresponde al estado actual de la noticia.")
    await db.commit()
    return {"id": item_id, "status": payload.status}


@bridge.get("/items")
async def bridge_items(status: NewsStatus = "draft", db: AsyncSession = Depends(get_db)):
    rows = await db.execute(text(
        "SELECT id,title,summary,source_name,source_url,published_at,category,locale,status,is_test,"
        "provider,created_at,approved_at FROM news_items WHERE status=:status "
        "ORDER BY created_at DESC,id DESC LIMIT 50"
    ), dict(status=status))
    return {"items": [dict(row) for row in rows.mappings()]}


router.include_router(bridge)


@router.post("/admin/news/ingest", dependencies=[Depends(simple_rate_limit(30, 60)), Depends(require_news_key)])
async def ingest_news(db: AsyncSession = Depends(get_db)):
    from app.integrations.news_ingest import ingest

    try:
        created = await ingest(db, get_settings())
    except SQLAlchemyError:
        # SQL exceptions may embed bound article text.
        raise AppError(503, "NEWS_STORE_UNAVAILABLE", "No se pudo guardar el lote de noticias.") from None
    return {"created": created}
