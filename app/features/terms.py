"""Version lookup and explicit acceptance of terms.

The console's published legal documents take precedence; without them the
configured URL/version or bundled legal documents apply.
"""
import hashlib
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.integrations.console_client import configured
from app.models.console_feed import ConsoleFeedItem
from app.models.user import User

router = APIRouter(prefix="/terms", tags=["terms"])


class Acceptance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=64)


async def console_documents(db):
    if not configured():
        return []
    row = await db.get(ConsoleFeedItem, ("legal", "current"))
    if row is None or row.status != "vigente":
        return []
    return row.payload.get("documents") or []


def has_real_content(document):
    content = document.get("content_md") or document.get("body") or ""
    if not isinstance(content, str):
        return False
    text_content = unicodedata.normalize("NFKD", content).encode("ascii", "ignore").decode().casefold()
    words = re.findall(r"[a-z0-9]+", text_content)
    compact = " ".join(words)
    return len(compact) >= 100 and not any(marker in compact for marker in (
        "contenido de demostracion", "texto de relleno", "lorem ipsum",
        "contenido de prueba", "pendiente de redaccion",
    ))


@lru_cache(maxsize=2)
def builtin_document(kind):
    content = (Path(__file__).with_name("legal") / f"{kind}.md").read_text(encoding="utf-8")
    return {
        "document": kind,
        "version": "agecare-app-20261208-2" if kind == "privacy" else "agecare-app-20261208-1",
        "requires_reacceptance": True, "content_md": content,
    }


async def effective_documents(db):
    documents = await console_documents(db)
    chosen = {doc["document"]: doc for doc in documents
              if isinstance(doc, dict) and doc.get("document") in ("terms", "privacy")
              and doc.get("version") and has_real_content(doc)}
    settings = get_settings()
    if not chosen and settings.terms_version and settings.terms_url is not None:
        return []  # The existing URL + version remains authoritative here.
    return [chosen.get(kind) or builtin_document(kind) for kind in ("terms", "privacy")]


def document_key(document):
    return f"{document['document']}@{document['version']}"[:64]


def combined_version(documents):
    joined = "+".join(sorted(document_key(item) for item in documents))
    # La aceptación admite 64 caracteres.
    return joined if len(joined) <= 64 else "docs-" + hashlib.sha256(joined.encode()).hexdigest()[:40]


async def console_terms(db, user, documents):
    rows = await db.execute(
        text("SELECT version,accepted_at FROM terms_acceptances WHERE user_id=:user_id ORDER BY accepted_at"),
        dict(user_id=user.id),
    )
    accepted = dict(rows.all())
    stamps, pending = [], False
    for document in documents:
        earlier = [value for key, value in accepted.items() if key.startswith(document["document"] + "@")]
        if document_key(document) in accepted:
            stamps.append(accepted[document_key(document)])
        elif earlier and not document.get("requires_reacceptance", True):
            stamps.append(earlier[-1])
        else:
            pending = True
    return {
        "configured": True, "version": combined_version(documents), "url": str(get_settings().terms_url or ""),
        "requires_acceptance": pending, "accepted_at": None if pending else max(stamps),
        "documents": [{"document": item["document"], "version": item["version"],
                       "effective_date": item.get("effective_date"),
                       "content": item.get("content_md") or item.get("body") or ""} for item in documents],
    }


@router.get("/current")
async def current_terms(response: Response, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    documents = await effective_documents(db)
    if documents:
        return await console_terms(db, user, documents)
    settings = get_settings()
    version = settings.terms_version
    if not version or settings.terms_url is None:
        return {"configured": False, "requires_acceptance": False}
    accepted = await db.scalar(
        text("SELECT accepted_at FROM terms_acceptances WHERE user_id=:user_id AND version=:version"),
        dict(user_id=user.id, version=version),
    )
    return {"configured": True, "version": version, "url": str(settings.terms_url),
            "requires_acceptance": accepted is None, "accepted_at": accepted}


@router.post("/accept")
async def accept_terms(payload: Acceptance, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    documents = await effective_documents(db)
    if documents:
        current = combined_version(documents)
        versions = [document_key(item) for item in documents]
    else:
        settings = get_settings()
        current = settings.terms_version if settings.terms_url is not None else ""
        versions = [current]
    if not current or payload.version != current:
        raise AppError(409, "TERMS_VERSION_CHANGED", "Consulta los términos vigentes antes de aceptar.")
    for version in versions:
        await db.execute(
            text("INSERT INTO terms_acceptances (user_id,version) VALUES (:user_id,:version) ON CONFLICT (user_id,version) DO NOTHING"),
            dict(user_id=user.id, version=version),
        )
    await db.commit()
    return {"version": payload.version, "accepted": True}
