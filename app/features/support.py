"""Private tickets and the support bridge."""
from hmac import compare_digest
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, Header
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, not_found, unauthorized
from app.core.rate_limit import simple_rate_limit
from app.integrations import console_client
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
    await db.commit()
    if console_client.configured():
        data = dict(ticket_id=str(ticket_id), subject=payload.subject, description=payload.message,
                    user_id=str(user.id), user_name=user.full_name, user_email=user.email,
                    user_role=user.profile_role.value, category=payload.category,
                    priority=payload.priority, context={})
        if payload.plan is not None:
            data["plan"] = payload.plan
        background.add_task(console_client.console.create_ticket, data)
    return {"id": ticket_id}


@router.post("/tickets/{ticket_id}/replies", status_code=201, dependencies=[Depends(simple_rate_limit(15, 60))])
async def user_reply(ticket_id: UUID, payload: UserReplyInput, background: BackgroundTasks,
                     user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    params = dict(ticket=ticket_id, user=user.id, reply=payload.reply_id, body=payload.body)
    if not await db.scalar(text("SELECT 1 FROM support_tickets WHERE id=:ticket AND user_id=:user"), params):
        raise not_found()
    inserted = await db.scalar(text(
        "INSERT INTO support_user_replies (id,ticket_id,body) VALUES (:reply,:ticket,:body) "
        "ON CONFLICT (id) DO NOTHING RETURNING id"), params)
    if inserted is None and not await db.scalar(text(
        "SELECT 1 FROM support_user_replies WHERE id=:reply AND ticket_id=:ticket AND body=:body"), params):
        raise AppError(409, "REPLY_ID_CONFLICT", "La respuesta ya fue registrada con otros datos.")
    await db.commit()
    if console_client.configured():
        background.add_task(console_client.console.add_reply, ticket_id, dict(
            reply_id=str(payload.reply_id), user_id=str(user.id), user_name=user.full_name, body=payload.body))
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
        if row.get("ticket_number") is not None:
            item.update(ticket_number=row["ticket_number"], resolved_at=row["resolved_at"],
                        can_rate=row["csat_survey_id"] is not None)
        items.append(item)
    return {"items": items}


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
