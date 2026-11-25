from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden
from app.core.rate_limit import check_rate_limit
from app.features.circle_router import member
from app.features.fcm import deliver_mobile
from app.models.enums import RoleType
from app.models.mobile_notices import HelpAlert
from app.models.patient_member import PatientMember
from app.models.user import User

router = APIRouter(prefix="/patients/{patient_id}/help-alerts", tags=["help"])
HELP_RECIPIENT_ROLES = (RoleType.FAMILY, RoleType.CAREGIVER)


class HelpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: UUID


async def _recipients(db, patient_id, actor_id):
    return list(await db.scalars(select(PatientMember.user_id).where(
        PatientMember.patient_id == patient_id,
        PatientMember.user_id != actor_id,
        PatientMember.role.in_(HELP_RECIPIENT_ROLES),
    )))


def _result(row):
    return {"recipients": row.recipients, "devices_accepted": row.devices_accepted}


@router.post("")
async def request_help(patient_id: UUID, payload: HelpRequest, response: Response,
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
    if not locked.devices_accepted:
        if (await member(db, patient_id, user)).role != RoleType.ELDER:
            raise forbidden()
        recipients = await _recipients(db, patient_id, user.id)
        locked.recipients = len(recipients)
        locked.devices_accepted = await deliver_mobile(db, recipients, "help")
        await db.commit()
    return _result(locked)
