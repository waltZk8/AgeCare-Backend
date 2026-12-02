"""Receive server-to-server support notices. No network calls in the transaction."""
import asyncio
import logging
from datetime import datetime
from hmac import compare_digest
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, TypeAdapter, ValidationError, field_validator,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rate_limit import check_rate_limit
from app.features.push import notify_user
from app.models.moderation import ModerationRemoval

router = APIRouter(prefix="/admin", tags=["admin"])
log = logging.getLogger(__name__)


class TicketNotice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    ticket_id: UUID
    ticket_number: int = Field(gt=0, le=2**63 - 1)
    subject: str = Field(min_length=1)
    user_id: UUID
    user_email: EmailStr


class TicketReply(TicketNotice):
    type: Literal["ticket.reply"]
    reply_id: UUID
    author_name: str = Field(min_length=1)
    body: str = Field(min_length=1, pattern=r"^[^\x00]+$")
    created_at: AwareDatetime

    @field_validator("created_at", mode="before")
    @classmethod
    def parse_iso_datetime(cls, value):
        if not isinstance(value, str):
            raise ValueError("Se requiere una fecha ISO 8601 con zona horaria.")
        return datetime.fromisoformat(value)


class TicketResolved(TicketNotice):
    type: Literal["ticket.resolved"]
    csat_survey_id: UUID


class ModerationDecision(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    type: Literal["moderation.decision"]
    moderation_item_id: UUID
    item_type: Literal["review", "caregiver_profile", "photo", "chat_message"]
    source_entity_id: UUID
    author_user_id: UUID | None = None
    decision: str = Field(min_length=1)
    action: Literal["remove", "keep"]
    reason_code: str | None = None
    decided_at: AwareDatetime


notice_adapter = TypeAdapter(Annotated[
    TicketReply | TicketResolved | ModerationDecision, Field(discriminator="type")])


async def read_notice(request: Request):
    settings = get_settings()
    token = settings.admin_app_notify_token.get_secret_value()
    if not token.strip():
        raise AppError(503, "INTEGRATION_DISABLED", "La recepción de avisos está desactivada.")
    ip = request.client.host if request.client else "unknown"
    check_rate_limit(("admin/notifications", ip), settings.admin_rate_limit_per_minute, 60)
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(value.encode(), token.encode()):
        raise AppError(401, "INVALID_SERVICE_TOKEN", "Token de servicio inválido.")
    key = request.headers.get("idempotency-key", "")
    if not key.isascii() or not key.isprintable() or not 1 <= len(key.strip()) <= 255:
        raise AppError(422, "VALIDATION_ERROR", "Idempotency-Key inválida.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise AppError(413, "PAYLOAD_TOO_LARGE", "El aviso supera el tamaño permitido.")
        body.extend(chunk)
    try:
        notice = notice_adapter.validate_json(body)
    except ValidationError:
        raise AppError(422, "VALIDATION_ERROR", "El aviso no cumple el contrato.") from None
    return key.strip(), notice


async def apply_decision(db, notice):
    # Se oculta sin borrar: una decisión posterior de mantener lo restaura.
    row = await db.get(ModerationRemoval, (notice.item_type, notice.source_entity_id))
    if notice.action == "keep":
        if row is not None:
            await db.delete(row)
        return
    if row is None:
        row = ModerationRemoval(item_type=notice.item_type, item_id=notice.source_entity_id)
        db.add(row)
    row.moderation_item_id = notice.moderation_item_id
    row.decided_at = notice.decided_at


async def store_notice(db, key, notice):
    """Devuelve «created», «duplicate» o «ignored»."""
    receipt = await db.execute(text("""
        INSERT INTO admin_notification_receipts (idempotency_key) VALUES (:key)
        ON CONFLICT (idempotency_key) DO NOTHING RETURNING idempotency_key
    """), {"key": key})
    if receipt.scalar_one_or_none() is None:
        return "duplicate"

    if isinstance(notice, ModerationDecision):
        await apply_decision(db, notice)
        await db.commit()
        return "created"

    params = dict(id=notice.ticket_id, owner=notice.user_id, number=notice.ticket_number)
    if isinstance(notice, TicketReply):
        # Preserve earlier public replies, including replies written by the legacy bridge.
        changes = """reply=CASE WHEN reply IS NULL THEN :body ELSE reply || :separator || :body END,
                     replied_at=:created"""
        params.update(body=notice.body, separator="\n\n", created=notice.created_at)
    else:
        changes = "resolved_at=COALESCE(resolved_at, CURRENT_TIMESTAMP), csat_survey_id=:survey"
        params["survey"] = notice.csat_survey_id
    updated = await db.execute(text(f"""
        UPDATE support_tickets SET ticket_number=:number, {changes}
        WHERE id=:id AND user_id=:owner RETURNING id
    """), params)
    if updated.scalar_one_or_none() is None:
        # La consola reintenta todo lo posterior a un aviso sin 2xx: un ticket que
        # la app no tiene (o de otra cuenta) se descarta sin aplicarlo.
        await db.rollback()
        log.warning("Console notice for an unknown ticket was ignored")
        return "ignored"
    await db.commit()
    return "created"


@router.post("/notifications")
async def receive_notice(response: Response, background: BackgroundTasks, delivery=Depends(read_notice),
                         db: AsyncSession = Depends(get_db)):
    try:
        async with asyncio.timeout(4):
            outcome = await store_notice(db, *delivery)
    except (TimeoutError, SQLAlchemyError):
        # Avoid logging bound SQL parameters (including private support text).
        raise AppError(503, "RECEIVER_UNAVAILABLE", "Vuelve a intentar el envío.") from None
    notice = delivery[1]
    if outcome == "created" and isinstance(notice, TicketNotice):
        background.add_task(notify_user, notice.user_id)  # Aviso genérico, sin el texto.
    response.status_code = 201 if outcome == "created" else 200
    if outcome == "ignored":
        return {"created": False, "ignored": True}
    return {"created": outcome == "created"}
