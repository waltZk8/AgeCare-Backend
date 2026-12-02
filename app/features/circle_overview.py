"""Resumen de solo lectura del círculo para el día local de Santiago."""

import logging
from datetime import datetime, time, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.capabilities import capabilities
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.features.routine import SANTIAGO, UTC, utc
from app.models.medication import ScheduledDose
from app.models.routine import RoutineActivity
from app.models.shared_care import CareControl
from app.models.user import User

router = APIRouter(tags=["circle-overview"])
logger = logging.getLogger(__name__)
LIMIT = 5
SCOPE = "Resumen informativo del círculo. No sustituye la indicación registrada."


async def _read_section(db, query, section, unavailable):
    # Un fallo SQL recuperable no debe invalidar las demás lecturas en PostgreSQL.
    try:
        async with db.begin_nested():
            return (await db.execute(query)).all()
    except DBAPIError as error:
        if error.connection_invalidated:
            raise
        logger.warning("Lectura de resumen no disponible (%s)", section)
        unavailable.append(section)
        return []


def _local_time(instant):
    return utc(instant).astimezone(SANTIAGO).strftime("%H:%M")


@router.get(
    "/patients/{patient_id}/overview",
    dependencies=[Depends(simple_rate_limit(max_requests=60, window_seconds=60))],
)
async def overview(
    patient_id: UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    membership = await member(db, patient_id, user)
    agenda_available = "routine.read" in capabilities(membership)
    today = datetime.now(SANTIAGO).date()
    start = datetime.combine(today, time.min, tzinfo=SANTIAGO).astimezone(UTC)
    end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=SANTIAGO).astimezone(UTC)
    unavailable = []
    activities = []
    if agenda_available:
        activities = await _read_section(
            db,
            select(RoutineActivity.scheduled_at, RoutineActivity.title)
            .where(
                RoutineActivity.patient_id == patient_id,
                RoutineActivity.completed_at.is_(None),
                RoutineActivity.scheduled_at >= start,
                RoutineActivity.scheduled_at < end,
            )
            .order_by(RoutineActivity.scheduled_at, RoutineActivity.id)
            .limit(LIMIT + 1),
            "actividades", unavailable,
        )
    doses = await _read_section(
        db,
        select(ScheduledDose.scheduled_at, ScheduledDose.name, ScheduledDose.dose)
        .where(
            ScheduledDose.patient_id == patient_id,
            ScheduledDose.status == "pending",
            ScheduledDose.scheduled_at >= start,
            ScheduledDose.scheduled_at < end,
        )
        .order_by(ScheduledDose.scheduled_at, ScheduledDose.id)
        .limit(LIMIT + 1),
        "tomas", unavailable,
    )
    controls = await _read_section(
        db,
        select(CareControl.control_date, CareControl.notes)
        .where(CareControl.patient_id == patient_id, CareControl.kind == 'control', CareControl.control_date >= today)
        .order_by(CareControl.control_date, CareControl.id)
        .limit(1),
        "controles", unavailable,
    )
    if len(unavailable) == (3 if agenda_available else 2):
        raise AppError(503, "OVERVIEW_UNAVAILABLE", "No se pudo consultar el resumen del círculo.")
    scope = SCOPE
    if unavailable:
        scope += " Información sin verificar: " + ", ".join(unavailable) + ". Vuelve a actualizar el resumen."
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "date": today,
        "agenda_available": agenda_available,
        "activities": [{"activity_time": _local_time(r.scheduled_at), "title": r.title}
                       for r in activities[:LIMIT]],
        "more_activities": len(activities) > LIMIT,
        "doses": [{"time": _local_time(r.scheduled_at), "name": r.name, "dose": r.dose}
                  for r in doses[:LIMIT]],
        "more_doses": len(doses) > LIMIT,
        "next_control": {"date": controls[0].control_date, "notes": controls[0].notes} if controls else None,
        "scope": scope,
    }
