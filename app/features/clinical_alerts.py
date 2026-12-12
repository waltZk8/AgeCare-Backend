"""I: thresholds and simulated falls, sharing G's durable alert/inbox."""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, BackgroundTasks, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from app.api.deps import get_current_user
from app.core import database
from app.core.capabilities import require_capability, capabilities
from app.core.config import get_settings, WearableSimulatorSettings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.features.routine import utc
from app.features.vitals import Reading
from app.models.dose_alert import DoseAlert
from app.models.mobile_notices import HelpAlert
from app.models.vital_threshold import VitalThreshold

router = APIRouter(prefix='/patients/{patient_id}', tags=['care-alerts'])
DEFAULTS = dict(heart_min=60.0, heart_max=100.0, spo2_min=95.0, spo2_max=100.0)
log = logging.getLogger(__name__)


class ThresholdInput(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    heart_min: float = Field(ge=20, le=300)
    heart_max: float = Field(ge=20, le=300)
    spo2_min: float = Field(ge=50, le=100)
    spo2_max: float = Field(ge=50, le=100)

    @model_validator(mode='after')
    def ordered(self):
        if self.heart_min >= self.heart_max or self.spo2_min >= self.spo2_max:
            raise ValueError('El límite inferior debe ser menor que el superior.')
        return self


def effective_threshold_values(row):
    return {key: getattr(row, key) for key in DEFAULTS} if row else dict(DEFAULTS)


async def threshold_values(db, patient_id):
    return effective_threshold_values(await db.get(VitalThreshold, patient_id))


def outside_threshold(kind, value, limits):
    prefix = {'heart_rate': 'heart', 'spo2': 'spo2'}.get(kind)
    if prefix is None:
        return None
    return not limits[prefix + '_min'] <= value <= limits[prefix + '_max']


async def alert_for_reading(db, reading):
    if not get_settings().clinical_alerts_enabled or reading.type not in ('heart_rate', 'spo2'):
        return False
    limits = await threshold_values(db, reading.patient_id)
    if outside_threshold(reading.type, reading.value, limits):
        db.add(DoseAlert(patient_id=reading.patient_id, kind='vital', vital_id=reading.id,
                         source=reading.source))
        return True
    return False


@router.get('/vital-thresholds')
async def thresholds(patient_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    require_capability(membership, 'vital_thresholds.read')
    response.headers['Cache-Control'] = 'private, no-store'
    return dict(**await threshold_values(db, patient_id), can_edit='vital_thresholds.write' in
                capabilities(membership),
                clinical_verified=False)


@router.put('/vital-thresholds')
async def set_thresholds(patient_id: UUID, payload: ThresholdInput, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    membership = await member(db, patient_id, user, lock=True)
    require_capability(membership, 'vital_thresholds.write')
    response.headers['Cache-Control'] = 'private, no-store'
    row = await db.get(VitalThreshold, patient_id)
    if row is None:
        row = VitalThreshold(patient_id=patient_id)
        db.add(row)
    for key, value in payload.model_dump().items():
        setattr(row, key, value)
    row.updated_by, row.updated_at = user.id, datetime.now(timezone.utc)
    await db.commit()
    return dict(**payload.model_dump(), clinical_verified=False)


class FallInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    client_id: UUID
    source: Literal['simulator', 'wearable']
    measured_at: datetime

    @model_validator(mode='after')
    def valid_time(self):
        # Same timestamp validation as the existing ingestion adapter.
        Reading(client_id=self.client_id, type='steps', value=0, measured_at=self.measured_at)
        return self


async def deliver_fall(help_id):
    """Use the existing help delivery and ring; no new scheduler or sound channel."""
    from app.features.help_alerts import _recipients, _send_ring
    from app.features.fcm import deliver_mobile
    try:
        async with asyncio.timeout(20):
            async with database.AsyncSessionLocal() as db:
                row = await db.scalar(select(HelpAlert).where(HelpAlert.id == help_id).with_for_update())
                if row is None or row.attended_at or row.cancelled_at or row.devices_accepted:
                    return
                ids = await _recipients(db, row.patient_id, row.author_id)
                row.recipients = len(ids)
                row.devices_accepted = await deliver_mobile(db, ids, 'help', payload_for=lambda _: {'simulation': 'true'})
                if row.devices_accepted:
                    row.sent_at = datetime.now(timezone.utc)
                await db.commit()
                accepted = row.devices_accepted
            if accepted:
                await _send_ring(help_id)
    except Exception:
        log.warning('Simulated fall help delivery unavailable')


@router.post('/fall-events', status_code=201, dependencies=[Depends(simple_rate_limit(12, 60))])
async def fall_event(patient_id: UUID, payload: FallInput, tasks: BackgroundTasks, response: Response,
                     db=Depends(get_db), user=Depends(get_current_user)):
    membership = await member(db, patient_id, user, lock=True)
    require_capability(membership, 'falls.write')
    response.headers['Cache-Control'] = 'private, no-store'
    if not get_settings().clinical_alerts_enabled or not WearableSimulatorSettings().wearable_simulator_enabled:
        raise AppError(409, 'SIMULATOR_DISABLED', 'La simulación de alertas no está habilitada.')
    row = await db.scalar(select(DoseAlert).where(DoseAlert.patient_id == patient_id,
        DoseAlert.event_client_id == payload.client_id))
    if row is not None:
        if row.source != payload.source or utc(row.event_at) != payload.measured_at.astimezone(timezone.utc):
            raise AppError(409, 'FALL_RETRY_CHANGED', 'El evento ya corresponde a otra solicitud.')
    else:
        help_row = HelpAlert(patient_id=patient_id, author_id=user.id, client_id=uuid4())
        db.add(help_row)
        await db.flush()
        row = DoseAlert(patient_id=patient_id, kind='fall', event_client_id=payload.client_id,
                        event_at=payload.measured_at.astimezone(timezone.utc), source=payload.source, help_id=help_row.id)
        db.add(row)
        await db.commit()
        await db.refresh(row)
        from app.jobs.dose_alerts import dispatch_pending
        tasks.add_task(deliver_fall, row.help_id)
        tasks.add_task(dispatch_pending)
    return dict(id=row.id, help_id=row.help_id, kind='fall', simulation=True, clinical_verified=False)
