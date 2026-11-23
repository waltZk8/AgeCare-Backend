"""Version lookup and explicit acceptance of configured terms."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.models.user import User

router = APIRouter(prefix="/terms", tags=["terms"])


class Acceptance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=64)


@router.get("/current")
async def current_terms(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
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
    settings = get_settings()
    if not settings.terms_version or settings.terms_url is None or payload.version != settings.terms_version:
        raise AppError(409, "TERMS_VERSION_CHANGED", "Consulta los términos vigentes antes de aceptar.")
    await db.execute(
        text("INSERT INTO terms_acceptances (user_id,version) VALUES (:user_id,:version) ON CONFLICT (user_id,version) DO NOTHING"),
        dict(user_id=user.id, version=payload.version),
    )
    await db.commit()
    return {"version": payload.version, "accepted": True}
