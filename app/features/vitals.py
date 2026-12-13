"""Adaptador de ingesta del prototipo. La procedencia simulada nunca se oculta."""

from collections import defaultdict
from datetime import datetime, time, timedelta
from statistics import fmean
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
from app.features.routine import SANTIAGO, UTC, utc
from app.features.spike_client import SLEEP_KIND
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.user import User
from app.models.vital import VitalReading
from app.models.vital_threshold import VitalThreshold

router = APIRouter(prefix="/patients/{patient_id}/vitals", tags=["vitals"])
UNITS = {"heart_rate": "bpm", "spo2": "%", "steps": "pasos"}
DISPLAY_TYPES = (*UNITS, SLEEP_KIND)
MAX_SUMMARY_ROWS_PER_TYPE = 20_000
MAX_CURVE_POINTS = 96
STEP_SOURCES = ("wearable", "manual", "simulator")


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
        **({"sleep_stages": (row.meta or {}).get("sleep_stages", {})}
           if row.type == SLEEP_KIND else {}),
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
    from app.features.clinical_alerts import threshold_values

    limits = await threshold_values(db, patient_id)
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "items": await latest_items(db, patient_id, limits),
        "can_simulate": can_simulate(membership),
        "spike_connected": False,
        "wellbeing_status": None,
    }


def can_simulate(membership):
    return WearableSimulatorSettings().wearable_simulator_enabled and membership.role in (
        RoleType.FAMILY, RoleType.CAREGIVER, RoleType.ELDER,
    )


async def latest_items(db, patient_id, limits):
    from app.features.clinical_alerts import outside_threshold

    items = []
    for kind in DISPLAY_TYPES:
        rows = (await db.scalars(select(VitalReading)
                .where(VitalReading.patient_id == patient_id, VitalReading.type == kind)
                .order_by(VitalReading.measured_at.desc(), VitalReading.id.desc())
                .limit(256 if kind == SLEEP_KIND else 1))).all()
        row = next(iter(rows), None)
        if row is not None and kind == SLEEP_KIND:
            day = utc(row.measured_at).astimezone(SANTIAGO).date()
            row = max(
                (reading for reading in rows if utc(reading.measured_at).astimezone(SANTIAGO).date() == day),
                key=lambda reading: reading.value,
            )
        if row:
            items.append(dict(dto(row), out_of_range=outside_threshold(row.type, row.value, limits)))
    return items


def day_summary(day, samples, *, kind, complete):
    source = None
    if kind == "steps" and samples:
        available = {row.source for row in samples}
        source = next((item for item in STEP_SOURCES if item in available), None)
        samples = [row for row in samples if row.source == source]
    values = [row.value for row in samples] if complete else []
    last = None
    if values:
        last = max(samples, key=lambda row: (row.value, row.measured_at, row.id)) if kind == SLEEP_KIND else samples[-1]
    stats = {
        "date": day,
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "average": fmean(values) if values else None,
        "total": (
            sum(values) if values and kind == "steps"
            else max(values) if values and kind == SLEEP_KIND else None
        ),
        "source": source if values else None,
        "complete": complete,
        "count": len(values),
        "latest": dto(last) if last is not None else None,
        "has_simulated": bool(values) and any(row.source == "simulator" for row in samples),
    }
    return stats, samples


def curve_points(rows):
    if len(rows) > MAX_CURVE_POINTS:
        rows = [rows[i * (len(rows) - 1) // (MAX_CURVE_POINTS - 1)] for i in range(MAX_CURVE_POINTS)]
    return [
        {"measured_at": utc(row.measured_at), "value": row.value, "source": row.source}
        for row in rows
    ]


async def build_summary(db, patient_id, first_day, last_day, now):
    """Agregación compartida por Monitoreo y las respuestas locales del asistente."""
    from app.features.clinical_alerts import effective_threshold_values

    now = utc(now)
    dates = [first_day + timedelta(days=i) for i in range((last_day - first_day).days + 1)]
    start = datetime.combine(first_day, time.min, tzinfo=SANTIAGO).astimezone(UTC)
    end = datetime.combine(last_day + timedelta(days=1), time.min, tzinfo=SANTIAGO).astimezone(UTC)
    threshold = await db.get(VitalThreshold, patient_id)
    limits = effective_threshold_values(threshold)
    signs = {}
    for kind in DISPLAY_TYPES:
        rows = (await db.scalars(
            select(VitalReading)
            .where(
                VitalReading.patient_id == patient_id, VitalReading.type == kind,
                VitalReading.measured_at >= start, VitalReading.measured_at < end, VitalReading.measured_at <= now,
            )
            .order_by(VitalReading.measured_at.desc(), VitalReading.id.desc())
            .limit(MAX_SUMMARY_ROWS_PER_TYPE + 1)
        )).all()
        by_day = defaultdict(list)
        for row in reversed(rows[:MAX_SUMMARY_ROWS_PER_TYPE]):
            by_day[utc(row.measured_at).astimezone(SANTIAGO).date()].append(row)
        # No presentar un día parcial como un total completo.
        cutoff = (
            utc(rows[MAX_SUMMARY_ROWS_PER_TYPE].measured_at).astimezone(SANTIAGO).date()
            if len(rows) > MAX_SUMMARY_ROWS_PER_TYPE else None
        )
        daily = [
            day_summary(day, by_day[day], kind=kind, complete=cutoff is None or day > cutoff)
            for day in dates
        ]
        prefix = {"heart_rate": "heart", "spo2": "spo2"}.get(kind)
        signs["sleep" if kind == SLEEP_KIND else kind] = {
            "threshold": (
                {"min": limits[f"{prefix}_min"], "max": limits[f"{prefix}_max"]}
                if threshold is not None and prefix else None
            ),
            "days": [stats for stats, _ in daily],
            "today_samples": curve_points(daily[-1][1]) if daily[-1][0]["complete"] else [],
            "has_simulated": any(stats["has_simulated"] for stats, _ in daily),
        }
    return signs, limits


@router.get("/summary")
async def summary(
    patient_id: UUID,
    response: Response,
    days: int = Query(7, ge=1, le=7),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    membership = await member(db, patient_id, user)
    response.headers["Cache-Control"] = "private, no-store"
    now = datetime.now(UTC)
    today = now.astimezone(SANTIAGO).date()
    signs, limits = await build_summary(db, patient_id, today - timedelta(days=days - 1), today, now)
    return {
        "items": await latest_items(db, patient_id, limits),
        "summary": signs,
        "can_simulate": can_simulate(membership),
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
            .where(VitalReading.patient_id == patient_id, VitalReading.type.in_(DISPLAY_TYPES))
            .order_by(VitalReading.measured_at.desc(), VitalReading.id.desc())
            .offset((page - 1) * 50)
            .limit(51)
        )
    )
    response.headers["Cache-Control"] = "private, no-store"
    return {"items": [dto(r) for r in rows[:50]], "has_more": len(rows) > 50}
