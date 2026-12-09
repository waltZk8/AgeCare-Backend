import base64
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, BackgroundTasks, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import and_, func, or_, select

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import AsyncSessionLocal, get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import check_rate_limit, simple_rate_limit
from app.features.auth.sessions import utc
from app.features.circle_router import member
from app.features.fcm import HELP_RING, active_sessions, deliver_mobile, get_sender
from app.features.push_copy import actor_name, copy
from app.models.enums import RoleType
from app.models.mobile_notices import DeviceToken, HelpAlert
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.product import RefreshSession
from app.models.user import User
from app.models.dose_alert import DoseAlert

router = APIRouter(prefix="/patients/{patient_id}/help-alerts", tags=["help"])
response_router = APIRouter(prefix="/help-alerts", tags=["help"])
HELP_RECIPIENT_ROLES = (RoleType.FAMILY, RoleType.CAREGIVER)
RING_WINDOW = timedelta(seconds=60)
RESPONSE_WINDOW = timedelta(minutes=15)
logger = logging.getLogger("agecare.help")


class HelpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: UUID


class HelpPreference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class RingTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: str = Field(min_length=20, max_length=400, repr=False)


def help_eligible(membership):
    return membership.role in HELP_RECIPIENT_ROLES or (
        membership.role == RoleType.DOCTOR and membership.help_enabled
    )


def help_receiver_filter():
    return or_(PatientMember.role.in_(HELP_RECIPIENT_ROLES), and_(
        PatientMember.role == RoleType.DOCTOR, PatientMember.help_enabled.is_(True),
    ))


async def _recipients(db, patient_id, actor_id):
    return list(await db.scalars(select(PatientMember.user_id).where(
        PatientMember.patient_id == patient_id,
        PatientMember.user_id != actor_id,
        help_receiver_filter(),
    )))


def _result(row):
    return {"recipients": row.recipients, "devices_accepted": row.devices_accepted}


def help_open(row, now, window=RESPONSE_WINDOW):
    return (row.attended_at is None and row.cancelled_at is None
            and utc(row.sent_at or row.created_at) + window > now)


async def _status(db, row):
    simulated_fall = await db.scalar(select(DoseAlert.id).where(DoseAlert.help_id == row.id)) is not None
    name = await db.scalar(select(User.full_name).where(User.id == row.attended_by)) if row.attended_by else None
    can_respond = help_open(row, datetime.now(timezone.utc))
    state = ("attended" if row.attended_at else "cancelled" if row.cancelled_at
             else "pending" if can_respond else "expired")
    return {**_result(row), "state": state, "attended_by": name, "simulation": simulated_fall,
            "patient_id": row.patient_id, "sent_at": row.sent_at,
            "response_until": utc(row.sent_at or row.created_at) + RESPONSE_WINDOW,
            "can_respond": can_respond}


def _cipher():
    key = hashlib.sha256(b"agecare-help-ring-v1\0" + get_settings().jwt_secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


async def _send_ring(alert_id):
    if get_sender() is None:
        return
    try:
        async with AsyncSessionLocal() as db:
            row = await db.get(HelpAlert, alert_id)
            if row is None or row.sent_at is None or not help_open(row, datetime.now(timezone.utc), RING_WINDOW):
                return
            recipients = await _recipients(db, row.patient_id, row.author_id)
            cipher = _cipher()
            await deliver_mobile(db, recipients, HELP_RING, payload_for=lambda device: {
                "ticket": cipher.encrypt(row.id.bytes + device.id.bytes + device.family_id.bytes).decode(),
            })
            await db.commit()
    except Exception:
        logger.warning("help_ring_unavailable")


@router.post("")
async def request_help(patient_id: UUID, payload: HelpRequest, response: Response, tasks: BackgroundTasks,
                       db=Depends(get_db), user=Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    membership = await member(db, patient_id, user)
    if membership.role != RoleType.ELDER:
        raise forbidden()
    check_rate_limit(("help_delivery_attempt", str(user.id)), max_requests=12, window_seconds=60)
    query = select(HelpAlert).where(
        HelpAlert.patient_id == patient_id, HelpAlert.author_id == user.id,
        HelpAlert.client_id == payload.client_id,
    )
    row = await db.scalar(query)
    if row is None:
        since = datetime.now(timezone.utc) - timedelta(minutes=1)
        count = await db.scalar(select(func.count()).select_from(HelpAlert).where(
            HelpAlert.author_id == user.id, HelpAlert.created_at >= since,
        ))
        if count >= 3:
            raise AppError(429, "HELP_ALERT_LIMIT", "Ya hiciste varios pedidos seguidos. Llama a tu familia o al 131.")
        row = HelpAlert(patient_id=patient_id, author_id=user.id, client_id=payload.client_id,
                        recipients=len(await _recipients(db, patient_id, user.id)))
        db.add(row)
    await db.commit()
    locked = await db.scalar(query.with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if locked is None:
        # Otra petición ya está enviando este pedido.
        return _result(row)
    if not locked.devices_accepted and locked.attended_at is None and locked.cancelled_at is None:
        if (await member(db, patient_id, user)).role != RoleType.ELDER:
            raise forbidden()
        recipients = await _recipients(db, patient_id, user.id)
        locked.recipients = len(recipients)
        title = await actor_name(db, user.id, RoleType.ELDER)
        name = await db.scalar(select(Patient.full_name).where(Patient.id == patient_id))
        preview = copy(title, f'Pidió ayuda para {name}.' if name else 'Pidió ayuda.')
        locked.devices_accepted = await deliver_mobile(
            db, recipients, "help", payload_for=lambda _: preview)
        if locked.devices_accepted:
            locked.sent_at = datetime.now(timezone.utc)
        await db.commit()
        if locked.devices_accepted:
            tasks.add_task(_send_ring, locked.id)
    return _result(locked)


@router.get("/mine/{client_id}")
async def my_request(patient_id: UUID, client_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    await member(db, patient_id, user)
    row = await db.scalar(select(HelpAlert).where(HelpAlert.patient_id == patient_id,
        HelpAlert.author_id == user.id, HelpAlert.client_id == client_id))
    if row is None:
        raise not_found()
    return await _status(db, row)


@router.post("/mine/{client_id}/cancel")
async def cancel_request(patient_id: UUID, client_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    await member(db, patient_id, user)
    row = await db.scalar(select(HelpAlert).where(HelpAlert.patient_id == patient_id,
        HelpAlert.author_id == user.id, HelpAlert.client_id == client_id).with_for_update())
    if row is None:
        raise not_found()
    now = datetime.now(timezone.utc)
    if row.attended_at is None and row.cancelled_at is None:
        row.cancelled_at = now
        await db.commit()
    return await _status(db, row)


async def _received_alert(db, alert_id, user, *, lock=False):
    query = select(HelpAlert).where(HelpAlert.id == alert_id)
    if lock:
        query = query.with_for_update()
    row = await db.scalar(query)
    fall = await db.scalar(select(DoseAlert).where(DoseAlert.help_id == alert_id))
    if row is None or (row.author_id == user.id and fall is None):
        raise not_found()
    membership = await member(db, row.patient_id, user)
    if not help_eligible(membership) and not (fall and membership.role in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR)):
        raise forbidden()
    return row


@response_router.get("/{alert_id}")
async def received_help(alert_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    row = await _received_alert(db, alert_id, user)
    return {**await _status(db, row), "by_me": row.attended_by == user.id}


@response_router.post("/{alert_id}/attend")
async def attend(alert_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    row = await _received_alert(db, alert_id, user, lock=True)
    now = datetime.now(timezone.utc)
    if help_open(row, now):
        row.attended_by, row.attended_at = user.id, now
        fall = await db.scalar(select(DoseAlert).where(DoseAlert.help_id == row.id).with_for_update())
        if fall and fall.attended_at is None:
            fall.attended_at, fall.attended_by = now, user.id
        await db.commit()
    return {**await _status(db, row), "by_me": row.attended_by == user.id}


@response_router.post("/ring/validate", dependencies=[Depends(simple_rate_limit(120, 60))])
async def validate_ring(payload: RingTicket, response: Response, db=Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        raw = _cipher().decrypt(payload.ticket.encode(), ttl=60)
        alert, device, family = (UUID(bytes=raw[i:i+16]) for i in (0, 16, 32))
    except (InvalidToken, ValueError):
        raise not_found() from None
    now = datetime.now(timezone.utc)
    row = await db.get(HelpAlert, alert)
    if row is None or row.sent_at is None or not help_open(row, now, RING_WINDOW):
        raise not_found()
    user_id = await db.scalar(select(DeviceToken.user_id).join(PatientMember, and_(
        PatientMember.user_id == DeviceToken.user_id, PatientMember.patient_id == row.patient_id,
    )).join(Patient, Patient.id == PatientMember.patient_id).where(
        DeviceToken.id == device, DeviceToken.family_id == family, DeviceToken.help_ring.is_(True),
        Patient.archived_at.is_(None), DeviceToken.user_id != row.author_id, help_receiver_filter(),
        select(RefreshSession.id).where(RefreshSession.family_id == family,
            RefreshSession.user_id == DeviceToken.user_id, *active_sessions(now)).exists(),
    ))
    if user_id is None:
        raise not_found()
    simulated_fall = await db.scalar(select(DoseAlert.id).where(DoseAlert.help_id == row.id)) is not None
    return {"id": row.id, "owner": user_id, "patient_id": row.patient_id, "simulation": simulated_fall,
            "expires_at": utc(row.sent_at) + RING_WINDOW}


async def _owner(db, patient_id, user, *, lock=False):
    membership = await member(db, patient_id, user, owner=True, lock=lock)
    if membership.role != RoleType.FAMILY:
        raise forbidden()


@router.get("/receivers")
async def receiver_settings(patient_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    await _owner(db, patient_id, user)
    rows = await db.execute(select(PatientMember.id, User.full_name, PatientMember.help_enabled)
        .join(User, User.id == PatientMember.user_id).where(PatientMember.patient_id == patient_id,
            PatientMember.role == RoleType.DOCTOR).order_by(User.full_name, PatientMember.id))
    return {"items": [{"id": mid, "name": name, "enabled": enabled} for mid, name, enabled in rows]}


@router.put("/receivers/{member_id}", status_code=204)
async def set_receiver(patient_id: UUID, member_id: UUID, payload: HelpPreference,
                       db=Depends(get_db), user=Depends(get_current_user)):
    await _owner(db, patient_id, user, lock=True)
    row = await db.scalar(select(PatientMember).where(PatientMember.id == member_id,
        PatientMember.patient_id == patient_id, PatientMember.role == RoleType.DOCTOR))
    if row is None:
        raise not_found()
    row.help_enabled = payload.enabled
    await db.commit()
