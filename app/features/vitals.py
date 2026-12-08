"""Adaptador de ingesta del prototipo. La procedencia simulada nunca se oculta."""

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.config import WearableSimulatorSettings
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.features.routine import UTC, utc
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.user import User
from app.models.vital import VitalReading

router = APIRouter(prefix="/patients/{patient_id}/vitals", tags=["vitals"])
UNITS = {"heart_rate": "bpm", "spo2": "%", "steps": "pasos"}


class Reading(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: UUID
    type: Literal["heart_rate", "spo2", "steps"]
    value: float = Field(ge=0, le=1000000, allow_inf_nan=False)
    measured_at: datetime

    @model_validator(mode="after")
    def validate_reading(self):
        if self.measured_at.tzinfo is None:
            raise ValueError("La medición debe incluir zona horaria.")
        if self.measured_at > datetime.now(UTC) + timedelta(minutes=5):
            raise ValueError("No se aceptan mediciones futuras.")
        if self.measured_at < datetime(2000, 1, 1, tzinfo=UTC):
            raise ValueError("La fecha no es válida.")
        if self.type == "spo2" and self.value > 100:
            raise ValueError("El porcentaje debe estar entre 0 y 100.")
        if self.type == "steps" and self.value != int(self.value):
            raise ValueError("Los pasos deben ser enteros.")
        return self


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["simulator", "manual"]
    readings: list[Reading] = Field(min_length=1, max_length=100)


def dto(row):
    return {
        "reading_id": row.id,
        "type": row.type,
        "value": row.value,
        "unit": row.unit,
        "measured_at": utc(row.measured_at),
        "source": row.source,
        "clinical_verified": False,
    }


@router.post(
    "/batch",
    dependencies=[Depends(simple_rate_limit(max_requests=10, window_seconds=60))],
)
async def ingest(
    patient_id: UUID,
    payload: Batch,
    tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    membership = await member(db, patient_id, user)
    if membership.role not in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.ELDER):
        raise forbidden()
    if payload.source == "simulator" and not WearableSimulatorSettings().wearable_simulator_enabled:
        raise AppError(
            409,
            "SIMULATOR_DISABLED",
            "La simulación no está habilitada en este servidor.",
        )
    await db.scalar(
        select(Patient.id).where(Patient.id == patient_id).with_for_update()
    )
    count = await db.scalar(
        select(func.count())
        .select_from(VitalReading)
        .where(VitalReading.patient_id == patient_id, VitalReading.source.in_(("simulator", "manual")))
    )
    inserted = 0
    alerts_created = 0
    for r in payload.readings:
        existing = await db.scalar(
            select(VitalReading).where(
                VitalReading.patient_id == patient_id,
                VitalReading.client_id == r.client_id,
            )
        )
        if existing:
            if (
                existing.source != payload.source
                or existing.type != r.type
                or existing.value != r.value
                or utc(existing.measured_at) != r.measured_at.astimezone(UTC)
            ):
                raise AppError(
                    409,
                    "VITAL_RETRY_CHANGED",
                    "Ese identificador ya corresponde a otra medición.",
                )
            continue
        existing = await db.scalar(
            select(VitalReading).where(
                VitalReading.patient_id == patient_id,
                VitalReading.type == r.type,
                VitalReading.measured_at == r.measured_at.astimezone(UTC),
                VitalReading.source == payload.source,
            )
        )
        if existing:
            if existing.value != r.value:
                raise AppError(
                    409, "VITAL_SAMPLE_CHANGED", "La muestra ya contiene otro valor."
                )
            continue
        if count + inserted >= 10000:
            raise AppError(
                409, "VITAL_LIMIT", "Se alcanzó el límite de lecturas del piloto."
            )
        reading = VitalReading(
                patient_id=patient_id,
                author_id=user.id,
                client_id=r.client_id,
                type=r.type,
                value=r.value,
                unit=UNITS[r.type],
                measured_at=r.measured_at.astimezone(UTC),
                source=payload.source,
            )
        db.add(reading)
        await db.flush()
        from app.features.clinical_alerts import alert_for_reading
        alerts_created += int(await alert_for_reading(db, reading))
        inserted += 1
    await db.commit()
    from app.jobs.dose_alerts import dispatch_pending
    if alerts_created:
        tasks.add_task(dispatch_pending)
    return {
        "inserted": inserted,
        "duplicates": len(payload.readings) - inserted,
        "source": payload.source,
        "clinical_verified": False,
    }


@router.get("/latest")
async def latest(
    patient_id: UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    membership = await member(db, patient_id, user)
    from app.features.clinical_alerts import outside_threshold, threshold_values

    limits = await threshold_values(db, patient_id)
    items = []
    for kind in UNITS:
        row = await db.scalar(
            select(VitalReading)
            .where(VitalReading.patient_id == patient_id, VitalReading.type == kind)
            .order_by(VitalReading.measured_at.desc(), VitalReading.id.desc())
            .limit(1)
        )
        if row:
            items.append(dict(dto(row), out_of_range=outside_threshold(row.type, row.value, limits)))
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "items": items,
        "can_simulate": WearableSimulatorSettings().wearable_simulator_enabled
        and membership.role in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.ELDER),
        "spike_connected": False,
        "wellbeing_status": None,
    }


@router.get("")
async def readings(
    patient_id: UUID,
    response: Response,
    page: int = Query(1, ge=1),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await member(db, patient_id, user)
    rows = list(
        await db.scalars(
            select(VitalReading)
            .where(VitalReading.patient_id == patient_id)
            .order_by(VitalReading.measured_at.desc(), VitalReading.id.desc())
            .offset((page - 1) * 50)
            .limit(51)
        )
    )
    response.headers["Cache-Control"] = "private, no-store"
    return {"items": [dto(r) for r in rows[:50]], "has_more": len(rows) > 50}
