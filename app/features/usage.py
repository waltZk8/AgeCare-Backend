"""Recepción de eventos de uso del piloto."""
from datetime import timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, Uuid, column, table
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import _bearer_scheme, get_current_user
from app.core.database import get_db
from app.core.exceptions import unauthorized
from app.core.rate_limit import simple_rate_limit
from app.core.security import TokenType, decode_payload
from app.integrations import console_client, console_delivery
from app.models.user import User

router = APIRouter(prefix="/usage", tags=["usage"])


class UsageEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    feature: Literal[
        "home", "caregiver_register", "home_traffic_light", "medications", "checkin",
        "photos", "entertainment", "ai_assistant", "marketplace", "premium_reports", "sos", "music_director",
    ]
    action: Literal["opened"]
    platform: Literal["ios", "android", "web"] | None = None
    app_version: str | None = Field(default=None, max_length=64)


class UsageBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    events: list[UsageEvent] = Field(min_length=1, max_length=50)


usage_table = table(
    "feature_usage_events", column("user_id", Uuid()), column("event_id", Uuid()),
    column("session_id", Uuid()), column("feature"), column("action"), column("received_at", DateTime(timezone=True)),
)


@router.post("/events", status_code=204, dependencies=[Depends(simple_rate_limit(60, 60))])
async def record_event(
    event: UsageEvent | UsageBatch,
    background: BackgroundTasks,
    user: User = Depends(get_current_user),
    credentials: HTTPAuthorizationCredentials = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
):
    session_id = decode_payload(credentials.credentials, TokenType.ACCESS).get("sid")
    if not session_id:
        raise unauthorized()
    events = event.events if isinstance(event, UsageBatch) else [event]
    sid = UUID(session_id)
    rows = [dict(user_id=user.id, session_id=sid, event_id=item.event_id, feature=item.feature, action=item.action) for item in events]
    statement = insert(usage_table).values(rows).on_conflict_do_nothing(
        index_elements=["user_id", "event_id"],
    )
    result = await db.execute(statement.returning(usage_table.c.event_id, usage_table.c.feature,
                                                  usage_table.c.received_at))
    aliases = {"home": "home_traffic_light", "caregiver_register": "checkin"}
    metadata = {item.event_id: item for item in reversed(events)}
    batch = []
    for event_id, feature, stamp in result:
        if stamp.tzinfo is None:  # SQLite QA stores the UTC server default without tzinfo.
            stamp = stamp.replace(tzinfo=timezone.utc)
        extra = metadata[event_id].model_dump(include={"platform", "app_version"}, exclude_none=True)
        if "app_version" in extra:
            extra["app_version"] = extra["app_version"][:20]  # Límite de la consola.
        batch.append(dict(event_id=str(event_id), occurred_at=stamp.isoformat(), user_id=str(user.id),
                          app_role=user.profile_role.value, feature_key=aliases.get(feature, feature),
                          session_id=str(sid), **extra))
        await console_delivery.stage(db, 'events', event_id, batch[-1], user.id)
    if batch:
        background.add_task(console_delivery.schedule, 'events', [(item['event_id'], user.id) for item in batch])
    await db.commit()
    return Response(status_code=204)
