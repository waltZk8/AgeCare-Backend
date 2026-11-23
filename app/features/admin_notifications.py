"""Receive server-to-server support notices. No network calls in the transaction."""
import asyncio
from datetime import datetime
from hmac import compare_digest
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, TypeAdapter, ValidationError, field_validator,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, not_found
from app.core.rate_limit import check_rate_limit

router = APIRouter(prefix="/admin", tags=["admin"])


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


notice_adapter = TypeAdapter(Annotated[TicketReply | TicketResolved, Field(discriminator="type")])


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


async def store_notice(db, key, notice):
    receipt = await db.execute(text("""
        INSERT INTO admin_notification_receipts (idempotency_key) VALUES (:key)
        ON CONFLICT (idempotency_key) DO NOTHING RETURNING idempotency_key
    """), {"key": key})
    if receipt.scalar_one_or_none() is None:
        return False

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
        raise not_found()
    await db.commit()
    return True


@router.post("/notifications")
async def receive_notice(response: Response, delivery=Depends(read_notice), db: AsyncSession = Depends(get_db)):
    try:
        async with asyncio.timeout(4):
            created = await store_notice(db, *delivery)
    except (TimeoutError, SQLAlchemyError):
        # Avoid logging bound SQL parameters (including private support text).
        raise AppError(503, "RECEIVER_UNAVAILABLE", "Vuelve a intentar el envío.") from None
    response.status_code = 201 if created else 200
    return {"created": created}
