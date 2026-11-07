"""Small authorized summary of stored records, without clinical interpretation."""
from datetime import datetime, timedelta, time, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.capabilities import capabilities
from app.features.circle_router import member
from app.features.routine import SANTIAGO, dto as activity_dto
from app.features.medications import dose_dto
from app.models.routine import RoutineActivity
from app.models.medication import ScheduledDose
from app.models.shared_care import CareControl

router = APIRouter(prefix='/patients/{patient_id}', tags=['patients'])


@router.get('/overview')
async def overview(patient_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    today = datetime.now(timezone.utc).astimezone(SANTIAGO).date()
    start = datetime.combine(today, time.min, tzinfo=SANTIAGO).astimezone(timezone.utc)
    end = datetime.combine(today+timedelta(days=1), time.min, tzinfo=SANTIAGO).astimezone(timezone.utc)
    agenda_allowed = 'routine.read' in capabilities(membership)
    activities = list(await db.scalars(select(RoutineActivity).where(
        RoutineActivity.patient_id == patient_id, RoutineActivity.scheduled_at >= start,
        RoutineActivity.scheduled_at < end, RoutineActivity.completed_at.is_(None))
        .order_by(RoutineActivity.scheduled_at, RoutineActivity.id).limit(4))) if agenda_allowed else []
    doses = list(await db.scalars(select(ScheduledDose).where(
        ScheduledDose.patient_id == patient_id, ScheduledDose.scheduled_at >= start,
        ScheduledDose.scheduled_at < end, ScheduledDose.status == 'pending')
        .order_by(ScheduledDose.scheduled_at, ScheduledDose.id).limit(4)))
    control = await db.scalar(select(CareControl).where(CareControl.patient_id == patient_id,
        CareControl.control_date >= today).order_by(CareControl.control_date, CareControl.id).limit(1))
    response.headers['Cache-Control'] = 'private, no-store'
    return {'date': today, 'timezone': 'America/Santiago', 'agenda_available': agenda_allowed,
        'activities': [activity_dto(row, membership, user) for row in activities[:3]],
        'more_activities': len(activities) > 3,
        'doses': [dose_dto(row, membership) for row in doses[:3]], 'more_doses': len(doses) > 3,
        'next_control': {'date': control.control_date, 'notes': control.notes} if control else None,
        'scope': 'Registros disponibles para hoy. Las dosis se muestran según la programación almacenada; no son nuevas indicaciones clínicas.'}
