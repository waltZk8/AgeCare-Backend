"""Lectura compartida; configuración e importación solo por el responsable."""
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member, require_confirmed
from app.features.routine import SANTIAGO
from app.features.wearable_provider import METRICS, fetch_spike, simulate, utc
from app.models.patient import Patient
from app.models.user import User
from app.models.wearable import WearableConnection, WearableReading, WearableImport

router = APIRouter(prefix='/patients/{patient_id}/wearable', tags=['wearable'])


class Configuration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['disabled', 'simulated', 'spike']
    version: int = Field(ge=0)
    acknowledge_simulation: bool = False


class Sync(BaseModel):
    model_config = ConfigDict(extra='forbid')
    day: date = Field(ge=date(2000, 1, 1), le=date(2100, 12, 30))
    version: int = Field(ge=1)
    client_id: UUID


def window(day):
    if day > datetime.now(timezone.utc).astimezone(SANTIAGO).date():
        raise AppError(422, 'WEARABLE_FUTURE_DAY', 'Elige hoy o una fecha anterior.')
    return (datetime.combine(day, time.min, tzinfo=SANTIAGO).astimezone(timezone.utc),
            datetime.combine(day + timedelta(days=1), time.min, tzinfo=SANTIAGO).astimezone(timezone.utc))


def allowed_modes(settings):
    result = ['disabled']
    if settings.wearable_simulation_enabled:
        result.append('simulated')
    if settings.wearable_spike_enabled and settings.spike_application_id and settings.spike_hmac_key.get_secret_value():
        result.append('spike')
    return result


async def connection(db, patient_id):
    return await db.scalar(select(WearableConnection).where(WearableConnection.patient_id == patient_id))


@router.get('')
async def readings(patient_id: UUID, response: Response,
                   on: date = Query(..., ge=date(2000, 1, 1), le=date(2100, 12, 30)),
                   page: int = Query(1, ge=1, le=1000),
                   db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    start, end = window(on)
    row = await connection(db, patient_id)
    mode = row.mode if row else 'disabled'
    items, last_sync = [], None
    if row and mode != 'disabled':
        samples = list(await db.scalars(select(WearableReading).where(
            WearableReading.connection_id == row.id, WearableReading.source == mode,
            WearableReading.measured_at >= start, WearableReading.measured_at < end)
            .order_by(WearableReading.measured_at.desc(), WearableReading.metric, WearableReading.id)
            .offset((page - 1) * 20).limit(21)))
        items = [{'metric': item.metric, 'label': METRICS[item.metric][0], 'unit': METRICS[item.metric][1],
                  'value': item.value, 'measured_at': utc(item.measured_at), 'duration_ms': item.duration_ms,
                  'source': item.source, 'is_simulated': item.source == 'simulated'} for item in samples]
        last_sync = await db.scalar(select(func.max(WearableImport.created_at)).where(
            WearableImport.connection_id == row.id, WearableImport.source == mode, WearableImport.day == on))
    response.headers['Cache-Control'] = 'private, no-store'
    return {'mode': mode, 'version': row.version if row else 0, 'date': on,
            'timezone': 'America/Santiago', 'can_manage': membership.is_owner and user.email_verified,
            'allowed_modes': allowed_modes(get_settings()) if membership.is_owner else [],
            'items': items[:20], 'has_more': len(items) > 20, 'last_sync_at': utc(last_sync) if last_sync else None}


@router.put('/configuration')
async def configure(patient_id: UUID, payload: Configuration,
                    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await member(db, patient_id, user, owner=True)
    require_confirmed(user)
    await db.scalar(select(Patient.id).where(Patient.id == patient_id).with_for_update())
    row = await connection(db, patient_id)
    if payload.version != (row.version if row else 0):
        raise AppError(409, 'WEARABLE_CHANGED', 'La configuración cambió. Actualiza antes de continuar.')
    if payload.mode not in allowed_modes(get_settings()):
        raise AppError(503, 'WEARABLE_MODE_DISABLED', 'Ese modo de pulsera no está habilitado en el servidor.')
    if payload.mode == 'simulated' and not payload.acknowledge_simulation:
        raise AppError(422, 'SIMULATION_ACK_REQUIRED', 'Confirma que usarás datos ficticios de una pulsera simulada.')
    if row is None:
        row = WearableConnection(patient_id=patient_id, mode=payload.mode, version=1)
        db.add(row)
    else:
        row.mode = payload.mode
        row.version += 1
    await db.commit()
    return {'mode': row.mode, 'version': row.version}


@router.post('/sync', dependencies=[Depends(simple_rate_limit(max_requests=5, window_seconds=60))])
async def sync(patient_id: UUID, payload: Sync,
               db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await member(db, patient_id, user, owner=True)
    require_confirmed(user)
    start, end = window(payload.day)
    # Serializa configuración/importaciones por paciente; el lote se confirma entero.
    await db.scalar(select(Patient.id).where(Patient.id == patient_id).with_for_update())
    row = await connection(db, patient_id)
    if not row or row.mode == 'disabled':
        raise AppError(409, 'WEARABLE_NOT_CONNECTED', 'Activa primero un modo de pulsera.')
    if payload.version != row.version:
        raise AppError(409, 'WEARABLE_CHANGED', 'La configuración cambió. Actualiza antes de continuar.')
    previous = await db.scalar(select(WearableImport).where(
        WearableImport.connection_id == row.id, WearableImport.client_id == payload.client_id))
    if previous:
        if previous.day != payload.day or previous.source != row.mode:
            raise AppError(409, 'WEARABLE_RETRY_CHANGED', 'Ese envío ya corresponde a otra importación.')
        return {'imported': previous.imported, 'source': previous.source, 'replayed': True}
    if row.mode not in allowed_modes(get_settings()):
        raise AppError(503, 'WEARABLE_MODE_DISABLED', 'Ese modo de pulsera no está habilitado en el servidor.')
    count = await db.scalar(select(func.count()).select_from(WearableImport).where(WearableImport.connection_id == row.id))
    if count >= 1000:
        raise AppError(409, 'WEARABLE_IMPORT_LIMIT', 'Este círculo alcanzó el límite de 1000 importaciones del piloto.')
    data = simulate(row.id, start, end) if row.mode == 'simulated' else await fetch_spike(get_settings(), str(row.id), start, end)
    existing = list(await db.scalars(select(WearableReading).where(
        WearableReading.connection_id == row.id, WearableReading.source == row.mode,
        WearableReading.measured_at >= start, WearableReading.measured_at < end)))
    known = {(item.metric, utc(item.measured_at), item.duration_ms): item.value for item in existing}
    added = []
    for metric, instant, duration, value in data:
        key = (metric, instant, duration)
        if key in known:
            if known[key] != value:
                raise AppError(409, 'WEARABLE_SAMPLE_CHANGED', 'El proveedor modificó una lectura existente. No se importó el lote; requiere revisión.')
            continue
        known[key] = value
        added.append(WearableReading(connection_id=row.id, source=row.mode, metric=metric,
                                     measured_at=instant, duration_ms=duration, value=value))
    total = await db.scalar(select(func.count()).select_from(WearableReading).where(WearableReading.connection_id == row.id))
    if total + len(added) > 10000:
        raise AppError(409, 'WEARABLE_STORAGE_LIMIT', 'Este círculo alcanzó el límite de 10000 lecturas del piloto.')
    db.add_all(added)
    db.add(WearableImport(connection_id=row.id, client_id=payload.client_id, source=row.mode,
                          day=payload.day, imported=len(added)))
    await db.commit()
    return {'imported': len(added), 'source': row.mode, 'replayed': False}
