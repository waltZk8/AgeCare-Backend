"""Rutina compartida con autorización por membresía y horarios de Santiago."""
from app.features.push import notify_agenda_changed, notify_members, notify_user

from datetime import date, time, datetime, timedelta, timezone
from importlib.resources import files
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, Query, Response, BackgroundTasks
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.core.capabilities import MEDICATION_REMINDER_ROLES, require_capability, capabilities
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.routine import RoutineActivity
from app.models.medication import Medication, ScheduledDose
from app.models.shared_care import CareControl
from app.models.user import User

with files('tzdata.zoneinfo').joinpath('America', 'Santiago').open('rb') as zone_file:
    SANTIAGO = ZoneInfo.from_file(zone_file, key='America/Santiago')
UTC = timezone.utc
router = APIRouter(prefix='/patients/{patient_id}/activities', tags=['routine'])
reminders_router = APIRouter(prefix='/patients/{patient_id}/reminders', tags=['routine'])
EDITORS = (RoleType.FAMILY, RoleType.CAREGIVER)
REMINDER_ROLES = (RoleType.ELDER, RoleType.FAMILY, RoleType.CAREGIVER)


@reminders_router.get('')
async def reminder_times(
    patient_id: UUID,
    response: Response,
    tracked: list[UUID] = Query(default=[], max_length=60),
    dose_hours: int = Query(24, ge=24, le=72),
    db=Depends(get_db),
    user=Depends(get_current_user),
):
    membership = await member(db, patient_id, user)
    if membership.role not in REMINDER_ROLES:
        raise forbidden()
    response.headers['Cache-Control'] = 'private, no-store'
    return await calendar_entries(db, membership, tracked, dose_hours)


async def calendar_entries(db, membership, tracked, dose_hours):
    patient_id = membership.patient_id
    now = datetime.now(UTC)
    limit = now + timedelta(days=7)
    day = now.astimezone(SANTIAGO).date()
    activities = []
    entries = []
    if 'routine.read' in capabilities(membership):
        pending = select(RoutineActivity.id, RoutineActivity.scheduled_at).where(
            RoutineActivity.patient_id == patient_id,
            RoutineActivity.completed_at.is_(None),
        )
        activities = (await db.execute(pending.where(
            RoutineActivity.scheduled_at > now, RoutineActivity.scheduled_at <= limit,
        ).order_by(RoutineActivity.scheduled_at, RoutineActivity.id).limit(60))).all()
        entries = [{'kind': 'activity', 'id': item, 'at': utc(at)} for item, at in activities]
        if tracked:
            recent = (await db.execute(pending.where(
                RoutineActivity.id.in_(tracked), RoutineActivity.scheduled_at <= now,
            ))).all()
            entries.extend({'kind': 'activity', 'id': item, 'at': utc(at)} for item, at in recent)
    controls = (await db.execute(select(CareControl.id, CareControl.control_date).where(
        CareControl.patient_id == patient_id, CareControl.kind == 'control',
        CareControl.control_date.between(day, day + timedelta(days=7)),
    ).order_by(CareControl.control_date, CareControl.id).limit(200))).all()
    dates = []
    for item, date in controls:
        at = datetime.combine(date, time(9), tzinfo=SANTIAGO).astimezone(UTC)
        if now < at <= limit:
            dates.append(at)
            entries.append({'kind': 'control', 'id': item, 'at': at})
    can_receive = membership.role in MEDICATION_REMINDER_ROLES
    if can_receive:
        # Medications share Santiago's calendar helpers from this module.
        from app.features.medications import extend_patient_horizon

        await extend_patient_horizon(db, patient_id, now)
        pending = select(ScheduledDose.id, ScheduledDose.scheduled_at).join(
            Medication, Medication.id == ScheduledDose.medication_id,
        ).where(ScheduledDose.patient_id == patient_id, ScheduledDose.status == 'pending',
                Medication.discontinued_at.is_(None))
        doses = (await db.execute(pending.where(
            ScheduledDose.scheduled_at > now,
            ScheduledDose.scheduled_at <= now + timedelta(hours=dose_hours),
        ).order_by(ScheduledDose.scheduled_at, ScheduledDose.id).limit(60))).all()
        if tracked:
            doses += (await db.execute(pending.where(
                ScheduledDose.id.in_(tracked), ScheduledDose.scheduled_at <= now,
            ))).all()
        entries.extend({'kind': 'dose', 'id': item, 'at': utc(at)} for item, at in doses)
    return {
        'times': sorted([*(utc(at) for _, at in activities), *dates])[:60],
        'entries': sorted(entries, key=lambda entry: entry['at']),
        'can_receive_medication_reminders': can_receive,
    }


def local_instant(day, clock):
    if clock.tzinfo is not None or clock.second or clock.microsecond:
        raise ValueError('Indica hora y minutos, sin zona horaria ni segundos.')
    naive = datetime.combine(day, clock)
    first = naive.replace(tzinfo=SANTIAGO, fold=0)
    if first.astimezone(UTC).astimezone(SANTIAGO).replace(tzinfo=None) != naive:
        raise ValueError('Esa hora no existe por el cambio de hora de Santiago. Elige otra hora.')
    if first.utcoffset() != naive.replace(tzinfo=SANTIAGO, fold=1).utcoffset():
        raise ValueError('Esa hora se repite por el cambio de hora de Santiago. Elige una hora fuera del cambio.')
    return first.astimezone(UTC)


class ActivityInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    title: str = Field(min_length=2, max_length=120)
    notes: str = Field(default='', max_length=1200)
    activity_date: date = Field(ge=date(2000,1,1), le=date(2100,12,31))
    activity_time: time

    @model_validator(mode='after')
    def validate_clock(self):
        try:
            local_instant(self.activity_date, self.activity_time)
        except ValueError as error:
            raise AppError(422,'INVALID_ACTIVITY_TIME',str(error)) from None
        return self


class ActivityCreate(ActivityInput):
    client_id: UUID


class ActivityEdit(ActivityInput):
    version: int = Field(ge=1)


class ActivityStatus(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['pending','done']
    version: int = Field(ge=1)


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def dto(row, membership, user):
    scheduled = utc(row.scheduled_at).astimezone(SANTIAGO)
    return {'activity_id':row.id, 'title':row.title, 'notes':row.notes,
            'activity_date':scheduled.date(), 'activity_time':scheduled.strftime('%H:%M'),
            'scheduled_at':utc(row.scheduled_at), 'timezone':'America/Santiago',
            'status':'done' if row.completed_at else 'pending', 'version':row.version,
            'completed_at':utc(row.completed_at) if row.completed_at else None,
            'can_edit':membership.role in EDITORS,
            'can_change_status':'routine.status' in capabilities(membership) and (membership.role in EDITORS or not row.completed_at or row.completed_by == user.id)}


@router.get('')
async def activities(patient_id: UUID, response: Response, on: date | None = Query(None,ge=date(2000,1,1),le=date(2100,12,31)), page: int = Query(1, ge=1), db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    require_capability(membership, 'routine.read')
    day = on or datetime.now(UTC).astimezone(SANTIAGO).date()
    start = datetime.combine(day,time.min,tzinfo=SANTIAGO).astimezone(UTC)
    end = datetime.combine(day+timedelta(days=1),time.min,tzinfo=SANTIAGO).astimezone(UTC)
    rows = list(await db.scalars(select(RoutineActivity).where(RoutineActivity.patient_id == patient_id, RoutineActivity.scheduled_at >= start, RoutineActivity.scheduled_at < end).order_by(RoutineActivity.scheduled_at, RoutineActivity.id).offset((page-1)*20).limit(21)))
    response.headers['Cache-Control'] = 'private, no-store'
    return {'items':[dto(row,membership,user) for row in rows[:20]], 'has_more':len(rows)>20,
            'can_edit':membership.role in EDITORS, 'date':day, 'timezone':'America/Santiago'}


@router.post('',status_code=201,dependencies=[Depends(simple_rate_limit(max_requests=15, window_seconds=60))])
async def create(patient_id: UUID, payload: ActivityCreate, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db,patient_id,user)
    if membership.role not in EDITORS:
        raise forbidden()
    await db.scalar(select(Patient.id).where(Patient.id == patient_id).with_for_update())
    scheduled = local_instant(payload.activity_date,payload.activity_time)
    existing = await db.scalar(select(RoutineActivity).where(RoutineActivity.patient_id == patient_id, RoutineActivity.client_id == payload.client_id))
    if existing:
        if existing.author_id != user.id or existing.title != payload.title or existing.notes != payload.notes or utc(existing.scheduled_at) != scheduled:
            raise AppError(409,'ACTIVITY_RETRY_CHANGED','Ese envío ya corresponde a otra actividad. Actualiza antes de repetirlo.')
        return dto(existing,membership,user)
    count = await db.scalar(select(func.count()).select_from(RoutineActivity).where(RoutineActivity.patient_id == patient_id))
    if count >= 1000:
        raise AppError(409,'ACTIVITY_LIMIT','Este círculo alcanzó el límite de 1000 actividades del piloto.')
    row = RoutineActivity(patient_id=patient_id,author_id=user.id,client_id=payload.client_id,title=payload.title,notes=payload.notes,scheduled_at=scheduled)
    db.add(row)
    await db.commit()
    background_tasks.add_task(notify_agenda_changed, patient_id)
    background_tasks.add_task(notify_members,patient_id,user.id,'routine.read','routine',resource_id=row.id)
    return dto(row,membership,user)


async def locked(db,patient_id,activity_id,version):
    row = await db.scalar(select(RoutineActivity).where(RoutineActivity.id == activity_id,RoutineActivity.patient_id == patient_id).with_for_update())
    if row is None:
        raise not_found()
    if row.version != version:
        raise AppError(409,'ACTIVITY_CHANGED','Otra persona cambió esta actividad. Actualiza la rutina antes de continuar.')
    return row


@router.patch('/{activity_id}')
async def edit(patient_id: UUID, activity_id: UUID, payload: ActivityEdit, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db,patient_id,user)
    if membership.role not in EDITORS:
        raise forbidden()
    row = await locked(db,patient_id,activity_id,payload.version)
    if row.completed_at:
        raise AppError(409,'ACTIVITY_COMPLETED','Vuelve la actividad a Pendiente antes de cambiar su contenido.')
    row.title,row.notes,row.scheduled_at = payload.title,payload.notes,local_instant(payload.activity_date,payload.activity_time)
    row.version += 1
    await db.commit()
    background_tasks.add_task(notify_agenda_changed, patient_id)
    background_tasks.add_task(notify_members,patient_id,user.id,'routine.read','routine',resource_id=row.id)
    return dto(row,membership,user)


@router.patch('/{activity_id}/status')
async def change_status(patient_id: UUID, activity_id: UUID, payload: ActivityStatus, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db,patient_id,user)
    require_capability(membership, 'routine.status')
    row = await locked(db,patient_id,activity_id,payload.version)
    if membership.role not in EDITORS and row.completed_at and row.completed_by != user.id:
        raise forbidden()
    if payload.status == ('done' if row.completed_at else 'pending'):
        return dto(row,membership,user)
    row.completed_at = datetime.now(UTC) if payload.status == 'done' else None
    row.completed_by = user.id if payload.status == 'done' else None
    row.version += 1
    await db.commit()
    background_tasks.add_task(notify_agenda_changed, patient_id)
    background_tasks.add_task(notify_members, patient_id, user.id, 'routine.read',
                              'activity_done' if payload.status == 'done' else 'update', resource_id=row.id)
    return dto(row,membership,user)


@router.delete('/{activity_id}',status_code=204)
async def delete(patient_id: UUID, activity_id: UUID, background_tasks: BackgroundTasks, version: int = Query(...,ge=1), db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db,patient_id,user)
    if membership.role not in EDITORS:
        raise forbidden()
    row = await locked(db,patient_id,activity_id,version)
    await db.delete(row)
    await db.commit()
    background_tasks.add_task(notify_agenda_changed, patient_id)
