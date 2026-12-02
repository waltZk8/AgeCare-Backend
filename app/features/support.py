"""Private tickets and the support bridge."""
from hmac import compare_digest
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, Header
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, not_found, unauthorized
from app.core.rate_limit import simple_rate_limit
from app.integrations import console_client, console_outbound, console_delivery
from app.models.user import User

router = APIRouter(prefix="/support", tags=["support"])


class TicketInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    category: Literal[
        "account_access", "wearable_sync", "alerts_push", "billing_plans", "medications", "other"
    ] = "other"
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    plan: Literal["free", "gold", "platinum", "provider"] | None = None
    subject: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=2000)


class ReplyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reply: str = Field(min_length=1, max_length=2000)


class UserReplyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reply_id: UUID = Field(default_factory=uuid4)
    body: str = Field(min_length=1, max_length=2000)


class RatingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str | None = Field(default=None, max_length=2000)
    rating: int = Field(ge=1, le=5, strict=True)


def require_support_key(x_agecare_support_key: str = Header(default="")):
    key = get_settings().support_bridge_key.get_secret_value()
    if len(key) < 32 or not compare_digest(key.encode(), x_agecare_support_key.encode()):
        raise unauthorized()


@router.post("/tickets", status_code=201, dependencies=[Depends(simple_rate_limit(8, 60))])
async def create_ticket(payload: TicketInput, background: BackgroundTasks, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    ticket_id = uuid4()
    params = dict(id=ticket_id, user_id=user.id, subject=payload.subject, message=payload.message,
                  category=payload.category)
    # Default writes also work during a rolling deployment against the old schema.
    if payload.priority != "medium" or payload.plan is not None:
        params.update(priority=payload.priority, plan=payload.plan)
    columns = ", ".join(params)
    values = ", ".join(":" + key for key in params)
    await db.execute(text(f"INSERT INTO support_tickets ({columns}) VALUES ({values})"), params)
    data = dict(ticket_id=str(ticket_id), subject=console_outbound.ticket_subject(payload.subject),
                    description=payload.message, user_id=str(user.id), user_name=user.full_name,
                    user_email=console_outbound.contact_email(user),
                    user_role=user.profile_role.value, category=payload.category,
                    priority=payload.priority, context={})
    if payload.plan is not None:
        data["plan"] = payload.plan
    await console_delivery.stage(db, 'tickets', ticket_id, data)
    await db.commit()
    background.add_task(console_delivery.schedule, 'tickets', [ticket_id])
    return {"id": ticket_id}


@router.post("/tickets/{ticket_id}/replies", status_code=201, dependencies=[Depends(simple_rate_limit(15, 60))])
async def user_reply(ticket_id: UUID, payload: UserReplyInput, background: BackgroundTasks,
                     user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    params = dict(ticket=ticket_id, user=user.id, reply=payload.reply_id, body=payload.body)
    query = "SELECT * FROM support_tickets WHERE id=:ticket AND user_id=:user"
    if db.get_bind().dialect.name == 'postgresql':
        query += ' FOR UPDATE'
    ticket = (await db.execute(text(query), params)).mappings().one_or_none()
    if ticket is None:
        raise not_found()
    existing = await db.scalar(text('SELECT 1 FROM support_user_replies WHERE id=:reply AND ticket_id=:ticket AND body=:body'), params)
    if ticket.get('console_closed_at') is not None and not existing:
        raise AppError(409, 'TICKET_CLOSED', 'Este ticket está cerrado. Puedes abrir un ticket nuevo.')
    inserted = await db.scalar(text(
        "INSERT INTO support_user_replies (id,ticket_id,body) VALUES (:reply,:ticket,:body) "
        "ON CONFLICT (id) DO NOTHING RETURNING id"), params)
    if inserted is None and not await db.scalar(text(
        "SELECT 1 FROM support_user_replies WHERE id=:reply AND ticket_id=:ticket AND body=:body"), params):
        raise AppError(409, "REPLY_ID_CONFLICT", "La respuesta ya fue registrada con otros datos.")
    if inserted is not None:
        ticket = (await db.execute(text("SELECT * FROM support_tickets WHERE id=:ticket"), params)).mappings().one()
        # La consola devuelve a «en curso» un ticket resuelto; la encuesta ya respondida se conserva.
        if ticket.get("resolved_at") is not None and ticket.get("rating") is None:
            await db.execute(text(
                "UPDATE support_tickets SET resolved_at=NULL, csat_survey_id=NULL WHERE id=:ticket"), params)
    if inserted is not None:
        await console_delivery.stage(db, 'replies', payload.reply_id, dict(
            reply_id=str(payload.reply_id), user_id=str(user.id), user_name=user.full_name[:120], body=payload.body))
    await db.commit()
    background.add_task(console_delivery.schedule, 'replies', [payload.reply_id])
    return {"id": payload.reply_id}


@router.get("/tickets")
async def own_tickets(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = await db.execute(
        text("SELECT * FROM support_tickets WHERE user_id=:user_id ORDER BY created_at DESC,id DESC LIMIT 50"),
        {"user_id": user.id},
    )
    # Explicit public fields also work against the pre-integration schema.
    fields = ("id", "subject", "message", "category", "reply", "rating", "created_at")
    items = []
    for row in rows.mappings():
        item = {field: row[field] for field in fields}
        item['closed'] = row.get('console_closed_at') is not None
        item['delivery_state'] = row.get('console_state')
        if row.get("ticket_number") is not None:
            item.update(ticket_number=row["ticket_number"], resolved_at=row["resolved_at"],
                        can_rate=row["csat_survey_id"] is not None)
        items.append(item)
    await attach_replies(db, user.id, items)
    return {"items": items}


async def attach_replies(db: AsyncSession, user_id: UUID, items: list):
    """Agrega lo que la propia persona respondió en cada ticket."""
    if not items:
        return
    try:
        rows = await db.execute(text(
            "SELECT r.* FROM support_user_replies r "
            "JOIN support_tickets t ON t.id=r.ticket_id WHERE t.user_id=:user_id ORDER BY r.created_at,r.id"
        ), {"user_id": user_id})
    except SQLAlchemyError:  # Esquema anterior sin respuestas de usuario.
        await db.rollback()
        return
    replies = {}
    for row in rows.mappings():
        replies.setdefault(str(row["ticket_id"]), []).append(
            {"id": row["id"], "body": row["body"], "created_at": row["created_at"],
             "delivery_state": row.get('console_state'), "delivery_error_code": row.get('console_error_code')})
    for item in items:
        item["replies"] = replies.get(str(item["id"]), [])


@router.put("/tickets/{ticket_id}/rating")
async def rate_ticket(ticket_id: UUID, payload: RatingInput, background: BackgroundTasks, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    params = dict(id=ticket_id, user_id=user.id, rating=payload.rating)
    query = "SELECT * FROM support_tickets WHERE id=:id AND user_id=:user_id"
    if db.get_bind().dialect.name == "postgresql":
        query += " FOR UPDATE"
    ticket = (await db.execute(text(query), params)).mappings().one_or_none()
    if ticket is None:
        raise not_found()
    if ticket.get("ticket_number") is not None:
        if ticket["csat_survey_id"] is None:
            raise not_found()
    elif ticket["reply"] is None:
        raise not_found()
    result = await db.execute(
        text("UPDATE support_tickets SET rating=:rating WHERE id=:id AND user_id=:user_id AND (rating IS NULL OR rating=:rating) RETURNING id"),
        params,
    )
    if result.scalar_one_or_none() is None:
        raise not_found()
    await db.commit()
    if console_client.configured():
        data = {"score": payload.rating}
        if payload.comment is not None:
            data["comment"] = payload.comment
        background.add_task(console_client.console.send_csat, ticket_id, data)
    return {"id": ticket_id, "rating": payload.rating}


@router.get("/bridge/tickets", dependencies=[Depends(require_support_key)])
async def bridge_tickets(db: AsyncSession = Depends(get_db)):
    rows = await db.execute(
        text("SELECT id,user_id,subject,message,category,created_at FROM support_tickets WHERE reply IS NULL ORDER BY created_at,id LIMIT 50")
    )
    return {"items": [dict(row) for row in rows.mappings()]}


@router.put("/bridge/tickets/{ticket_id}/reply", dependencies=[Depends(require_support_key)])
async def reply_ticket(ticket_id: UUID, payload: ReplyInput, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        text("UPDATE support_tickets SET reply=:reply, replied_at=COALESCE(replied_at, CURRENT_TIMESTAMP) WHERE id=:id AND (reply IS NULL OR reply=:reply) RETURNING id"),
        dict(id=ticket_id, reply=payload.reply),
    )
    if result.scalar_one_or_none() is None:
        raise not_found()
    await db.commit()
    return {"id": ticket_id}
