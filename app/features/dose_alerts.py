"""Per-circle management of missing confirmations; no medical decisions."""
from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.config import get_settings, WearableSimulatorSettings
from app.core.exceptions import forbidden, not_found
from app.features.circle_router import member
from app.features.routine import utc
from app.models.dose_alert import DoseAlert
from app.models.medication import ScheduledDose
from app.models.enums import RoleType
from app.models.mobile_notices import HelpAlert

router = APIRouter(prefix='/patients/{patient_id}/dose-alerts', tags=['dose-alerts'])
ALERT_ROLES = (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR)


async def allowed(db, patient, user):
    membership = await member(db, patient, user)
    if membership.role not in ALERT_ROLES:
        raise forbidden('Tu rol no administra las alertas de cuidado de este círculo.')
    return membership


def dto(alert, dose):
    return dict(id=alert.id, kind=alert.kind, source=alert.source, help_id=alert.help_id,
                simulation=alert.kind == 'fall' or alert.source == 'simulator',
                dose_id=alert.dose_id, scheduled_at=utc(dose.scheduled_at) if dose else None,
                name=dose.name if dose else None, dose=dose.dose if dose else None,
                dose_status=dose.status if dose else None, detected_at=utc(alert.detected_at),
                attended_at=utc(alert.attended_at) if alert.attended_at else None,
                attended_by=alert.attended_by)


@router.get('')
async def listing(patient_id: UUID, response: Response, page: int = Query(1, ge=1),
                  db=Depends(get_db), user=Depends(get_current_user)):
    await allowed(db, patient_id, user)
    rows = list(await db.execute(select(DoseAlert, ScheduledDose).outerjoin(ScheduledDose, ScheduledDose.id == DoseAlert.dose_id)
        .where(DoseAlert.patient_id == patient_id).order_by(DoseAlert.detected_at.desc(), DoseAlert.id.desc())
        .offset((page-1)*20).limit(21)))
    response.headers['Cache-Control'] = 'private, no-store'
    return dict(items=[dto(alert, dose) for alert, dose in rows[:20]], has_more=len(rows)>20,
                can_simulate_fall=get_settings().clinical_alerts_enabled and
                WearableSimulatorSettings().wearable_simulator_enabled)


@router.post('/{alert_id}/attend')
async def attend(patient_id: UUID, alert_id: UUID, db=Depends(get_db), user=Depends(get_current_user)):
    await allowed(db, patient_id, user)
    # Same lock order as help_alerts.attend: help first, then its care alert.
    help_id = await db.scalar(select(DoseAlert.help_id).where(DoseAlert.id == alert_id, DoseAlert.patient_id == patient_id))
    help_row = await db.scalar(select(HelpAlert).where(HelpAlert.id == help_id).with_for_update()) if help_id else None
    alert = await db.scalar(select(DoseAlert).where(DoseAlert.id == alert_id, DoseAlert.patient_id == patient_id).with_for_update())
    if alert is None:
        raise not_found()
    if alert.attended_at is None:
        alert.attended_at, alert.attended_by = datetime.now(timezone.utc), user.id
        if help_row and help_row.attended_at is None:
            help_row.attended_at, help_row.attended_by = alert.attended_at, user.id
        await db.commit()
    dose = await db.get(ScheduledDose, alert.dose_id) if alert.dose_id else None
    return dto(alert, dose)
