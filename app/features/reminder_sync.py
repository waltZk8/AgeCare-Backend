"""Credenciales limitadas a identificadores y horarios de la agenda."""
from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select, update

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, rate_limited
from app.core.rate_limit import simple_rate_limit
from app.features.auth.sessions import utc
from app.features.fcm import active_sessions
from app.features.push import _lock_mobile_session
from app.features.routine import REMINDER_ROLES, calendar_entries
from app.models.mobile_notices import ReminderSyncCredential
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.product import RefreshSession

router = APIRouter(prefix="/reminder-sync", tags=["reminder-sync"])
TOKEN = re.compile(r"ars1_[A-Za-z0-9_-]{43}")


class CalendarCircle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    tracked: list[UUID] = Field(default_factory=list, max_length=60)


class CalendarRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    circles: list[CalendarCircle] = Field(min_length=1, max_length=60)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def active_credential(token_hash, now):
    return select(ReminderSyncCredential).where(
        ReminderSyncCredential.token_hash == token_hash,
        select(RefreshSession.id).where(
            RefreshSession.family_id == ReminderSyncCredential.family_id,
            RefreshSession.user_id == ReminderSyncCredential.user_id,
            *active_sessions(now),
        ).exists(),
    )


def rejected():
    return AppError(401, "REMINDER_SYNC_REJECTED", "La credencial de agenda ya no está disponible.")


@router.post("/credential", dependencies=[Depends(simple_rate_limit(30, 60))])
async def issue(request: Request, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    family = await _lock_mobile_session(db, request, user.id)
    now = datetime.now(timezone.utc)
    expires = await db.scalar(select(RefreshSession.expires_at).where(
        RefreshSession.family_id == family, RefreshSession.user_id == user.id, *active_sessions(now),
    ).limit(1))
    if expires is None:
        raise rejected()
    row = await db.get(ReminderSyncCredential, family)
    if row is None:
        row = ReminderSyncCredential(family_id=family, user_id=user.id)
        db.add(row)
    token = "ars1_" + secrets.token_urlsafe(32)
    expires_at = min(utc(expires), now + timedelta(days=30))
    row.token_hash = digest(token)
    row.expires_at = expires_at
    row.read_after = None
    await db.commit()
    response.headers["Cache-Control"] = "private, no-store"
    return {"token": token, "expires_at": expires_at}


@router.post("/calendar", dependencies=[Depends(simple_rate_limit(180, 60))])
async def read_calendar(payload: CalendarRequest, request: Request, response: Response, db=Depends(get_db)):
    token = request.headers.get("authorization", "").removeprefix("Bearer ")
    if not TOKEN.fullmatch(token):
        raise rejected()
    token_hash = digest(token)
    now = datetime.now(timezone.utc)
    credential = await db.scalar(active_credential(token_hash, now))
    if credential is None:
        raise rejected()
    if utc(credential.expires_at) <= now:
        raise AppError(401, "REMINDER_SYNC_EXPIRED", "La credencial de agenda venció.")
    read = await db.execute(update(ReminderSyncCredential).where(
        ReminderSyncCredential.token_hash == token_hash,
        or_(ReminderSyncCredential.read_after.is_(None), ReminderSyncCredential.read_after <= now),
    ).values(read_after=now + timedelta(seconds=5)).execution_options(synchronize_session=False))
    if not read.rowcount:
        raise rate_limited()
    user_id = credential.user_id
    await db.commit()

    tracked = {circle.id: circle.tracked for circle in payload.circles}
    result = {}
    members = (await db.scalars(select(PatientMember).join(Patient).where(
        PatientMember.patient_id.in_(tracked), PatientMember.user_id == user_id,
        PatientMember.role.in_(REMINDER_ROLES), Patient.archived_at.is_(None),
    ))).all()
    for membership in members:
        data = await calendar_entries(db, membership, tracked[membership.patient_id], 72)
        result[str(membership.patient_id)] = {
            "entries": data["entries"], "medications": data["can_receive_medication_reminders"],
        }
    if await db.scalar(active_credential(token_hash, datetime.now(timezone.utc))) is None:
        raise rejected()
    response.headers["Cache-Control"] = "private, no-store"
    return {"circles": result, "unavailable": [pid for pid in tracked if str(pid) not in result]}
