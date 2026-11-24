"""Positive news with editorial controls and offline source URL validation."""
from datetime import datetime, timezone
from hmac import compare_digest
import re
from typing import Literal
import unicodedata
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.news_urls import canonical_source_url
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found, unauthorized
from app.core.rate_limit import simple_rate_limit
from app.models.enums import RoleType
from app.models.user import User

router = APIRouter(tags=["news"])
NewsStatus = Literal["draft", "approved", "published", "rejected"]
Category = Literal["ciencia", "naturaleza", "cultura", "comunidad", "innovacion", "salud_bienestar", "otros"]
LOCALE_PATTERN = r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$"
# Editorial heuristic. Fold accents,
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


def editorial_blocked(value: str) -> bool:
    folded = "".join(char for char in unicodedata.normalize("NFKD", value.casefold())
                     if not unicodedata.combining(char))
    folded = re.sub(r"[^a-z0-9]+", " ", folded)
    return bool(_blocked.search(folded))


# Frozen Unicode Emoji/So and Emoji_Modifier_Base ranges. The stdlib regex
# engine does not expose these Unicode properties. Flags use pairs of indicators.
_EMOJI_BASE = (
    "["
    r"\u00a9\u00ae\u2122\u2195-\u2199\u21a9-\u21aa\u231a-\u231b\u2328\u23cf\u23e9-\u23f3\u23f8-\u23fa"
    r"\u24c2\u25aa-\u25ab\u25b6\u25c0\u2600-\u2604\u260e\u2611\u2614-\u2615\u2618\u261d\u2620"
    r"\u2622-\u2623\u2626\u262a\u262e-\u262f\u2638-\u263a\u2640\u2642\u2648-\u2653\u265f-\u2660\u2663"
    r"\u2665-\u2666\u2668\u267b\u267e-\u267f\u2692-\u2697\u2699\u269b-\u269c\u26a0-\u26a1\u26a7"
    r"\u26aa-\u26ab\u26b0-\u26b1\u26bd-\u26be\u26c4-\u26c5\u26c8\u26ce-\u26cf\u26d1\u26d3-\u26d4"
    r"\u26e9-\u26ea\u26f0-\u26f5\u26f7-\u26fa\u26fd\u2702\u2705\u2708-\u270d\u270f\u2712\u2714\u2716"
    r"\u271d\u2721\u2728\u2733-\u2734\u2744\u2747\u274c\u274e\u2753-\u2755\u2757\u2763-\u2764"
    r"\u2795-\u2797\u27a1\u27b0\u27bf\u2b05-\u2b07\u2b1b-\u2b1c\u2b50\u2b55\u3297\u3299\U0001f004"
    r"\U0001f0cf\U0001f170-\U0001f171\U0001f17e-\U0001f17f\U0001f18e\U0001f191-\U0001f19a"
    r"\U0001f201-\U0001f202\U0001f21a\U0001f22f\U0001f232-\U0001f23a\U0001f250-\U0001f251"
    r"\U0001f300-\U0001f321\U0001f324-\U0001f393\U0001f396-\U0001f397\U0001f399-\U0001f39b"
    r"\U0001f39e-\U0001f3f0\U0001f3f3-\U0001f3f5\U0001f3f7-\U0001f3fa\U0001f400-\U0001f4fd"
    r"\U0001f4ff-\U0001f53d\U0001f549-\U0001f54e\U0001f550-\U0001f567\U0001f56f-\U0001f570"
    r"\U0001f573-\U0001f57a\U0001f587\U0001f58a-\U0001f58d\U0001f590\U0001f595-\U0001f596"
    r"\U0001f5a4-\U0001f5a5\U0001f5a8\U0001f5b1-\U0001f5b2\U0001f5bc\U0001f5c2-\U0001f5c4"
    r"\U0001f5d1-\U0001f5d3\U0001f5dc-\U0001f5de\U0001f5e1\U0001f5e3\U0001f5e8\U0001f5ef\U0001f5f3"
    r"\U0001f5fa-\U0001f64f\U0001f680-\U0001f6c5\U0001f6cb-\U0001f6d2\U0001f6d5-\U0001f6d8"
    r"\U0001f6dc-\U0001f6e5\U0001f6e9\U0001f6eb-\U0001f6ec\U0001f6f0\U0001f6f3-\U0001f6fc"
    r"\U0001f7e0-\U0001f7eb\U0001f7f0\U0001f90c-\U0001f93a\U0001f93c-\U0001f945\U0001f947-\U0001f9ff"
    r"\U0001fa70-\U0001fa7c\U0001fa80-\U0001fa8a\U0001fa8e-\U0001fac6\U0001fac8\U0001facd-\U0001fadc"
    r"\U0001fadf-\U0001faea\U0001faef-\U0001faf8"
    "]"
)
_TONE_BASE = (
    "["
    r"\u261d\u26f9\u270a-\u270d\U0001f385\U0001f3c2-\U0001f3c4\U0001f3c7\U0001f3ca-\U0001f3cc"
    r"\U0001f442-\U0001f443\U0001f446-\U0001f450\U0001f466-\U0001f478\U0001f47c\U0001f481-\U0001f483"
    r"\U0001f485-\U0001f487\U0001f48f\U0001f491\U0001f4aa\U0001f574-\U0001f575\U0001f57a\U0001f590"
    r"\U0001f595-\U0001f596\U0001f645-\U0001f647\U0001f64b-\U0001f64f\U0001f6a3\U0001f6b4-\U0001f6b6"
    r"\U0001f6c0\U0001f6cc\U0001f90c\U0001f90f\U0001f918-\U0001f91f\U0001f926\U0001f930-\U0001f939"
    r"\U0001f93c-\U0001f93e\U0001f977\U0001f9b5-\U0001f9b6\U0001f9b8-\U0001f9b9\U0001f9bb"
    r"\U0001f9cd-\U0001f9cf\U0001f9d1-\U0001f9dd\U0001fac3-\U0001fac5\U0001faf0-\U0001faf8"
    "]"
)
_EMOJI_PART = rf"(?:{_TONE_BASE}\ufe0f?[🏻-🏿]|{_EMOJI_BASE}\ufe0f?)"
_EMOJI = re.compile(rf"(?:[🇦-🇿]{{2}}|🏴[\U000e0061-\U000e007a]+\U000e007f|{_EMOJI_PART}(?:\u200d{_EMOJI_PART})*)")


def valid_emoji(value):
    if isinstance(value, str) and len(value) <= 16 and _EMOJI.fullmatch(value):
        return value
    return None


class NewsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=160)
    summary: str = Field(min_length=1, max_length=300)
    source_name: str = Field(min_length=1, max_length=120)
    source_url: str = Field(min_length=1, max_length=2048)
    image_url: str | None = Field(default=None, max_length=2048)
    emoji: str | None = Field(default=None, max_length=16)
    image_credit: str | None = Field(default=None, max_length=160)
    published_at: datetime
    category: Category
    locale: str = Field(default="es", min_length=2, max_length=35, pattern=LOCALE_PATTERN)
    is_test: bool = Field(default=False, strict=True)

    @field_validator("emoji", mode="before")
    @classmethod
    def validate_emoji(cls, value):
        return valid_emoji(value)

    @field_validator("source_url", "image_url")
    @classmethod
    def validate_url(cls, value):
        if value is None:
            return None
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
        if editorial_blocked(value):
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
    image_url: str | None = Field(default=None, max_length=2048)
    emoji: str | None = Field(default=None, max_length=16)
    image_credit: str | None = Field(default=None, max_length=160)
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
        "SELECT id,title,summary,source_name,source_url,image_url,image_credit,emoji,published_at,category FROM news_items "
        "WHERE status='published' AND is_test=false AND locale=:locale "
        "ORDER BY published_at DESC,id DESC LIMIT :limit"
    ), dict(locale=locale, limit=limit))
    return {"items": [dict(row) for row in rows.mappings()]}


bridge = APIRouter(prefix="/news/bridge", dependencies=[
    Depends(simple_rate_limit(30, 60)), Depends(require_news_key),
])


async def insert_draft(db: AsyncSession, payload: NewsInput, provider: Literal["manual", "gemini"]):
    item_id = uuid4()
    values = payload.model_dump()
    if payload.image_url and not payload.image_credit:
        values["image_credit"] = f"Imagen: {payload.source_name}"[:160]
    result = await db.execute(text(
        "INSERT INTO news_items "
        "(id,title,summary,source_name,source_url,image_url,image_credit,emoji,published_at,category,locale,is_test,status,provider) "
        "VALUES (:id,:title,:summary,:source_name,:source_url,:image_url,:image_credit,:emoji,:published_at,:category,:locale,:is_test,'draft',:provider) "
        "ON CONFLICT (source_url) DO NOTHING RETURNING id"
    ).bindparams(bindparam("published_at", type_=DateTime(timezone=True))),
        dict(id=item_id, provider=provider, **values))
    return item_id if result.scalar_one_or_none() is not None else None


@bridge.post("/items", status_code=201)
async def create_item(payload: NewsInput, db: AsyncSession = Depends(get_db)):
    item_id = await insert_draft(db, payload, "manual")
    if item_id is None:
        raise AppError(409, "NEWS_DUPLICATE", "Esta fuente ya tiene una noticia registrada.")
    await db.commit()
    return {"id": item_id, "status": "draft"}


async def transition_status(db: AsyncSession, item_id: UUID, status: NewsStatus):
    # Conditional UPDATE is atomic under PostgreSQL READ COMMITTED: competing
    # requests recheck the current state after the other writer commits.
    result = await db.execute(text(
        "UPDATE news_items SET status=:status, "
        "approved_at=CASE WHEN :status='approved' THEN CURRENT_TIMESTAMP ELSE approved_at END "
        "WHERE id=:id AND ((status='draft' AND :status IN ('approved','rejected')) "
        "OR (status='approved' AND :status IN ('published','rejected')) "
        "OR (status='published' AND :status='rejected')) RETURNING id"
    ), dict(id=item_id, status=status))
    if result.scalar_one_or_none() is None:
        exists = await db.scalar(text("SELECT id FROM news_items WHERE id=:id"), dict(id=item_id))
        if exists is None:
            raise not_found()
        raise AppError(409, "NEWS_INVALID_TRANSITION", "La transición no corresponde al estado actual de la noticia.")


@bridge.post("/items/{item_id}/status")
async def change_status(item_id: UUID, payload: StatusInput, db: AsyncSession = Depends(get_db)):
    await transition_status(db, item_id, payload.status)
    await db.commit()
    return {"id": item_id, "status": payload.status}


@bridge.get("/items")
async def bridge_items(status: NewsStatus = "draft", db: AsyncSession = Depends(get_db)):
    rows = await db.execute(text(
        "SELECT id,title,summary,source_name,source_url,image_url,image_credit,emoji,published_at,category,locale,status,is_test,"
        "provider,created_at,approved_at FROM news_items WHERE status=:status "
        "ORDER BY created_at DESC,id DESC LIMIT 50"
    ), dict(status=status))
    return {"items": [dict(row) for row in rows.mappings()]}


@bridge.post("/backfill-images")
async def backfill_images(db: AsyncSession = Depends(get_db)):
    from app.integrations.news_ingest import backfill_published

    try:
        return await backfill_published(db, get_settings())
    except SQLAlchemyError:
        raise AppError(503, "NEWS_STORE_UNAVAILABLE", "No se pudo actualizar el lote de noticias.") from None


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
