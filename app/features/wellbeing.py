"""Transparent operational indicator, intentionally not a clinical score."""
from datetime import datetime, time, timedelta
from uuid import UUID
from fastapi import APIRouter, Depends, Response
from sqlalchemy import column, table, Uuid, DateTime, String, select, func
from app.api.deps import get_current_user
from app.core.database import get_db
from app.features.dose_alerts import allowed
from app.features.moderation_removals import visible
from app.features.routine import SANTIAGO, UTC
from app.models.dose_alert import DoseAlert
from app.models.care_note import CareNote

router = APIRouter(tags=['wellbeing'])
DISCLAIMER = 'Orientativo, sin validación clínica; no reemplaza atención médica.'
checkins = table('daily_checkins', column('message_id', Uuid()), column('patient_id', Uuid()),
                 column('created_at', DateTime(timezone=True)), column('mood', String()))


def now_utc():
    return datetime.now(UTC)


def evaluate(doses, vitals, falls, incidents, mood):
    reasons = []
    if falls:
        reasons.append('Hay una simulación de caída pendiente de atención.')
    if doses:
        reasons.append('Hay tomas sin confirmación pendientes de revisión.')
    if vitals:
        reasons.append('Hay alertas de signos vitales pendientes de revisión.')
    if incidents:
        reasons.append('Hay incidentes registrados hoy.')
    if mood is None:
        reasons.append('Hoy todavía no hay un check-in de cómo se siente la persona.')
    else:
        reasons.append(f'En su último check-in de hoy la persona indicó: {mood}.')
    state = ('red' if falls or mood == 'mal' else
             'yellow' if doses or vitals or incidents or mood in (None, 'regular') else 'green')
    return state, reasons


@router.get('/patients/{patient_id}/wellbeing')
async def wellbeing(patient_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    await allowed(db, patient_id, user)
    today = now_utc().astimezone(SANTIAGO).date()
    start = datetime.combine(today, time.min, tzinfo=SANTIAGO).astimezone(UTC)
    end = datetime.combine(today+timedelta(days=1), time.min, tzinfo=SANTIAGO).astimezone(UTC)
    def alerts(kind):
        return select(func.count()).select_from(DoseAlert).where(DoseAlert.patient_id == patient_id,
            DoseAlert.kind == kind, DoseAlert.attended_at.is_(None)).scalar_subquery()
    incidents = select(func.count()).select_from(CareNote).where(CareNote.patient_id == patient_id,
        CareNote.kind == 'incident', CareNote.occurred_at >= start, CareNote.occurred_at < end).scalar_subquery()
    mood = select(checkins.c.mood).where(checkins.c.patient_id == patient_id,
        checkins.c.created_at >= start, checkins.c.created_at < end,
        visible('chat_message', checkins.c.message_id)).order_by(checkins.c.created_at.desc(),checkins.c.message_id.desc()).limit(1).scalar_subquery()
    # One statement: no partial green response when one input cannot be read.
    doses, vitals, falls, count, latest = (await db.execute(select(alerts('dose'), alerts('vital'), alerts('fall'), incidents, mood))).one()
    state, reasons = evaluate(doses, vitals, falls, count, latest)
    response.headers['Cache-Control'] = 'private, no-store'
    return dict(patient_id=patient_id, date=today, timezone='America/Santiago', state=state,
        reasons=reasons, disclaimer=DISCLAIMER, rule_version='1',
        inputs=dict(open_dose_alerts=doses, open_vital_alerts=vitals, open_fall_alerts=falls, incidents_today=count, checkin=latest))
