"""Medicación transcrita; nunca calcula dosis ni modifica tratamientos clínicos."""

import hashlib, json
from datetime import date, datetime, time, timedelta
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response
from app.features.push import notify_agenda_changed
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, or_, select, func
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.capabilities import MEDICATION_REMINDER_ROLES
from app.core.rate_limit import simple_rate_limit
from app.core.exceptions import AppError, forbidden, not_found
from app.features.circle_router import member
from app.features.routine import SANTIAGO, UTC, local_instant, utc
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.medication import Medication, ScheduledDose
from app.models.user import User

router = APIRouter(tags=["medications"])
EDITORS = (RoleType.FAMILY, RoleType.DOCTOR)


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    dose: str = Field(min_length=1, max_length=120)
    instructions: str = Field(default="", max_length=1200)
    times: list[str] = Field(min_length=1, max_length=8)
    days_of_week: list[int] = Field(
        default_factory=lambda: list(range(7)), min_length=1, max_length=7
    )
    start_date: date = Field(ge=date(2000, 1, 1), le=date(2100, 12, 31))
    end_date: date | None = None

    @model_validator(mode="after")
    def validate_plan(self):
        if self.end_date and (
            self.end_date < self.start_date or self.end_date > date(2100, 12, 31)
        ):
            raise ValueError(
                "La fecha final debe ser posterior o igual al inicio y no superar 2100."
            )
        if (
            len(set(self.times)) != len(self.times)
            or len(set(self.days_of_week)) != len(self.days_of_week)
            or any(d < 0 or d > 6 for d in self.days_of_week)
        ):
            raise ValueError(
                "Revisa los horarios y los días de la semana; no deben repetirse."
            )
        for value in self.times:
            import re

            if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                raise ValueError("Usa horarios HH:MM de 24 horas.")
        self.times = sorted(self.times)
        self.days_of_week = sorted(self.days_of_week)
        return self


class CreatePlan(PlanInput):
    client_id: UUID


class EditPlan(PlanInput):
    version: int = Field(ge=1)


class VersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


class DoseLog(VersionInput):
    status: Literal["taken", "omitted"]
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def validate_reason(self):
        self.reason = self.reason.strip()
        if self.status == "omitted" and not self.reason:
            raise ValueError("Indica el motivo de la omisión.")
        return self


def plan_dto(row):
    return {
        "medication_id": row.id,
        "name": row.name,
        "dose": row.dose,
        "instructions": row.instructions,
        "times": row.times,
        "days_of_week": row.days_of_week,
        "start_date": row.start_date,
        "end_date": row.end_date,
        "version": row.version,
        "discontinued": row.discontinued_at is not None,
    }


def dose_dto(row, membership):
    local = utc(row.scheduled_at).astimezone(SANTIAGO)
    return {
        "dose_id": row.id,
        "medication_id": row.medication_id,
        "name": row.name,
        "dose": row.dose,
        "instructions": row.instructions,
        "scheduled_at": utc(row.scheduled_at),
        "time": local.strftime("%H:%M"),
        "status": row.status,
        "reason": row.reason,
        "version": row.version,
        "can_log": membership.role == RoleType.CAREGIVER and row.status == "pending",
    }


async def lock_patient(db, patient_id):
    row = await db.scalar(
        select(Patient).where(Patient.id == patient_id).with_for_update()
    )
    if row.timezone != "America/Santiago":
        raise AppError(
            422,
            "MEDICATION_TIMEZONE",
            "Este piloto requiere zona horaria America/Santiago para programar medicamentos.",
        )
    return row


def plan_instants(plan, start, end, *, skip_dst=False, reverse=False):
    days = range((end - start).days + 1)
    for offset in reversed(days) if reverse else days:
        day = start + timedelta(days=offset)
        if day.weekday() not in plan.days_of_week:
            continue
        for value in reversed(plan.times) if reverse else plan.times:
            try:
                yield local_instant(day, time.fromisoformat(value))
            except ValueError as error:
                if not skip_dst:
                    raise AppError(422, "MEDICATION_DST", str(error)) from None


async def generate_doses(db, plan, now=None, cutoff=None, *, extend=False):
    """Materializa los horarios vigentes. Una extensión nunca repone el pasado."""
    now = now or datetime.now(UTC)
    today = now.astimezone(SANTIAGO).date()
    start = max(today, plan.start_date)
    if extend:
        start = max(start, cutoff.astimezone(SANTIAGO).date())
    end = min(today + timedelta(days=13), plan.end_date or date(2100, 12, 31))
    if plan.discontinued_at is not None or start > end:
        return
    existing = list(
        await db.scalars(
            select(ScheduledDose).where(
                ScheduledDose.medication_id == plan.id,
                ScheduledDose.scheduled_at
                >= datetime.combine(start, time.min, tzinfo=SANTIAGO).astimezone(UTC),
                ScheduledDose.scheduled_at
                < datetime.combine(
                    end + timedelta(days=1), time.min, tzinfo=SANTIAGO
                ).astimezone(UTC),
            )
        )
    )
    occupied = {utc(d.scheduled_at) for d in existing if d.status != "cancelled"}
    same_revision = {
        utc(d.scheduled_at) for d in existing if d.plan_version == plan.version
    }
    rows = [
        dict(patient_id=plan.patient_id, medication_id=plan.id,
             plan_version=plan.version, name=plan.name, dose=plan.dose,
             instructions=plan.instructions, scheduled_at=instant)
        for instant in plan_instants(plan, start, end, skip_dst=extend)
        if (cutoff is None or instant >= cutoff)
        and instant not in occupied and instant not in same_revision
    ]
    if extend and rows:
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else postgres_insert
        await db.execute(
            insert(ScheduledDose).on_conflict_do_nothing(
                index_elements=["medication_id", "plan_version", "scheduled_at"]
            ),
            rows,
        )
    elif rows:
        db.add_all(ScheduledDose(**row) for row in rows)


async def missing_horizon(db, patient_id, now):
    """Busca el último horario materializado por versión sin recorrer todas las tomas."""
    today = now.astimezone(SANTIAGO).date()
    end = today + timedelta(days=13)
    latest = (
        select(ScheduledDose.medication_id, ScheduledDose.plan_version,
               func.max(ScheduledDose.scheduled_at).label("last"))
        .where(ScheduledDose.patient_id == patient_id, ScheduledDose.scheduled_at >= now)
        .group_by(ScheduledDose.medication_id, ScheduledDose.plan_version)
        .subquery()
    )
    rows = await db.execute(
        select(Medication, latest.c.last)
        .outerjoin(latest, and_(latest.c.medication_id == Medication.id,
                                latest.c.plan_version == Medication.version))
        .where(Medication.patient_id == patient_id, Medication.discontinued_at.is_(None),
               Medication.start_date <= end,
               or_(Medication.end_date.is_(None), Medication.end_date >= today))
        .execution_options(populate_existing=True)
    )
    result = []
    for plan, last in rows:
        latest_expected = next(plan_instants(
            plan, max(today, plan.start_date), min(end, plan.end_date or end),
            skip_dst=True, reverse=True,
        ), None)
        if latest_expected is not None and latest_expected >= now and (
            last is None or utc(last) < latest_expected
        ):
            result.append((plan, max(now, utc(last) + timedelta(microseconds=1)) if last else now))
    return result


async def extend_patient_horizon(db, patient_id, now=None):
    now = now or datetime.now(UTC)
    if not await missing_horizon(db, patient_id, now):
        return
    patient = await lock_patient(db, patient_id)
    if patient.archived_at is not None:
        raise forbidden("La ficha está archivada o ya no está disponible.")
    # Plan edits, suspensions and dose logging take the same patient lock.
    # A second reader sees the committed frontier before generating a tail.
    for plan, cutoff in await missing_horizon(db, patient_id, now):
        await generate_doses(db, plan, now, cutoff, extend=True)
    await db.commit()


async def ensure_horizon(db, now=None):
    """Job idempotente, reutiliza el mismo modelo/API; no envía notificaciones."""
    now = now or datetime.now(UTC)
    ids = list(
        await db.scalars(
            select(Medication.patient_id)
            .join(Patient, Patient.id == Medication.patient_id)
            .where(Medication.discontinued_at.is_(None), Patient.archived_at.is_(None))
            .distinct()
        )
    )
    issues = []
    for pid in ids:
        try:
            await extend_patient_horizon(db, pid, now)
        except AppError as error:
            await db.rollback()
            issues.append({"patient_id": str(pid), "code": error.code})
    return issues


@router.get("/patients/{patient_id}/medications")
async def plans(
    patient_id: UUID,
    response: Response,
    page: int = Query(1, ge=1),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    membership = await member(db, patient_id, user)
    rows = list(
        await db.scalars(
            select(Medication)
            .where(Medication.patient_id == patient_id)
            .order_by(Medication.created_at.desc(), Medication.id)
            .offset((page - 1) * 20)
            .limit(21)
        )
    )
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "items": [plan_dto(p) for p in rows[:20]],
        "has_more": len(rows) > 20,
        "can_edit": membership.role in EDITORS,
        "can_record_doses": membership.role == RoleType.CAREGIVER,
        "can_receive_medication_reminders": membership.role in MEDICATION_REMINDER_ROLES,
        "timezone": "America/Santiago",
        "schedule_horizon_days": 14,
        "native_reminders_ready": False,
        "date": datetime.now(UTC).astimezone(SANTIAGO).date(),
    }


@router.post(
    "/patients/{patient_id}/medications",
    status_code=201,
    dependencies=[Depends(simple_rate_limit(max_requests=15, window_seconds=60))],
)
async def create(
    patient_id: UUID,
    payload: CreatePlan,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if (await member(db, patient_id, user)).role not in EDITORS:
        raise forbidden()
    await lock_patient(db, patient_id)
    values = payload.model_dump(mode="json", exclude={"client_id"})
    digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
    row = await db.scalar(
        select(Medication).where(
            Medication.patient_id == patient_id,
            Medication.client_id == payload.client_id,
        )
    )
    if row:
        if row.author_id != user.id or row.request_hash != digest:
            raise AppError(
                409,
                "MEDICATION_RETRY_CHANGED",
                "Ese envío corresponde a otro registro. Actualiza el plan.",
            )
        return plan_dto(row)
    count = await db.scalar(
        select(func.count())
        .select_from(Medication)
        .where(Medication.patient_id == patient_id)
    )
    if count >= 100:
        raise AppError(
            409,
            "MEDICATION_LIMIT",
            "Este círculo alcanzó el límite de 100 medicamentos del piloto.",
        )
    row = Medication(
        patient_id=patient_id,
        author_id=user.id,
        request_hash=digest,
        **payload.model_dump()
    )
    db.add(row)
    await db.flush()
    await generate_doses(db, row)
    await db.commit()
    background_tasks.add_task(notify_agenda_changed, patient_id, medications=True)
    return plan_dto(row)


@router.patch(
    "/patients/{patient_id}/medications/{medication_id}",
    dependencies=[Depends(simple_rate_limit(max_requests=20, window_seconds=60))],
)
async def edit(
    patient_id: UUID,
    medication_id: UUID,
    payload: EditPlan,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if (await member(db, patient_id, user)).role not in EDITORS:
        raise forbidden()
    await lock_patient(db, patient_id)
    row = await db.scalar(
        select(Medication)
        .where(Medication.id == medication_id, Medication.patient_id == patient_id)
        .with_for_update()
    )
    if row is None:
        raise not_found()
    if row.version != payload.version or row.discontinued_at:
        raise AppError(
            409,
            "MEDICATION_CHANGED",
            "El medicamento cambió o está descontinuado. Actualiza antes de editar.",
        )
    now = datetime.now(UTC)
    future = await db.scalars(
        select(ScheduledDose).where(
            ScheduledDose.medication_id == row.id,
            ScheduledDose.status == "pending",
            ScheduledDose.scheduled_at >= now,
        )
    )
    for d in future:
        d.status = "cancelled"
        d.version += 1
    for key, value in payload.model_dump(exclude={"version"}).items():
        setattr(row, key, value)
    row.version += 1
    await db.flush()
    await generate_doses(db, row, now, cutoff=now)
    await db.commit()
    background_tasks.add_task(notify_agenda_changed, patient_id, medications=True)
    return plan_dto(row)


@router.post("/patients/{patient_id}/medications/{medication_id}/discontinue")
async def discontinue(
    patient_id: UUID,
    medication_id: UUID,
    payload: VersionInput,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if (await member(db, patient_id, user)).role not in EDITORS:
        raise forbidden()
    await lock_patient(db, patient_id)
    row = await db.scalar(
        select(Medication)
        .where(Medication.id == medication_id, Medication.patient_id == patient_id)
        .with_for_update()
    )
    if row is None:
        raise not_found()
    if row.version != payload.version:
        raise AppError(
            409,
            "MEDICATION_CHANGED",
            "El medicamento cambió. Actualiza antes de continuar.",
        )
    row.discontinued_at = datetime.now(UTC)
    row.version += 1
    future = await db.scalars(
        select(ScheduledDose).where(
            ScheduledDose.medication_id == row.id,
            ScheduledDose.status == "pending",
            ScheduledDose.scheduled_at >= row.discontinued_at,
        )
    )
    for d in future:
        d.status = "cancelled"
        d.version += 1
    await db.commit()
    background_tasks.add_task(notify_agenda_changed, patient_id, medications=True)
    return plan_dto(row)


@router.get("/patients/{patient_id}/doses")
async def doses(
    patient_id: UUID,
    response: Response,
    on: date | None = Query(None, ge=date(2000, 1, 1), le=date(2100, 12, 31)),
    page: int = Query(1, ge=1),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    membership = await member(db, patient_id, user)
    now = datetime.now(UTC)
    today = now.astimezone(SANTIAGO).date()
    day = on or today
    if today <= day <= today + timedelta(days=13):
        await extend_patient_horizon(db, patient_id, now)
    start = datetime.combine(day, time.min, tzinfo=SANTIAGO).astimezone(UTC)
    end = datetime.combine(
        day + timedelta(days=1), time.min, tzinfo=SANTIAGO
    ).astimezone(UTC)
    rows = list(
        await db.scalars(
            select(ScheduledDose)
            .where(
                ScheduledDose.patient_id == patient_id,
                ScheduledDose.scheduled_at >= start,
                ScheduledDose.scheduled_at < end,
                ScheduledDose.status != "cancelled",
            )
            .order_by(ScheduledDose.scheduled_at, ScheduledDose.id)
            .offset((page - 1) * 20)
            .limit(21)
        )
    )
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "items": [dose_dto(d, membership) for d in rows[:20]],
        "has_more": len(rows) > 20,
        "date": day,
        "timezone": "America/Santiago",
        "native_reminders_ready": False,
        "can_record_doses": membership.role == RoleType.CAREGIVER,
        "can_receive_medication_reminders": membership.role in MEDICATION_REMINDER_ROLES,
    }


@router.get("/doses/{dose_id}")
async def dose_reminder_detail(
    dose_id: UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    row = await db.get(ScheduledDose, dose_id)
    if row is None:
        raise not_found()
    membership = await member(db, row.patient_id, user)
    if membership.role not in MEDICATION_REMINDER_ROLES:
        raise forbidden()
    plan = await db.get(Medication, row.medication_id)
    if plan is None:
        raise not_found()
    if row.status in ("taken", "omitted"):
        reminder_status = "recorded"
    elif plan.discontinued_at is not None:
        reminder_status = "suspended"
    elif row.status == "cancelled":
        reminder_status = "cancelled"
    else:
        reminder_status = "pending"
    response.headers["Cache-Control"] = "private, no-store"
    return {**dose_dto(row, membership), "can_log": False, "reminder_status": reminder_status}


@router.post(
    "/doses/{dose_id}/log",
    dependencies=[Depends(simple_rate_limit(max_requests=30, window_seconds=60))],
)
async def log_dose(
    dose_id: UUID,
    payload: DoseLog,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    row = await db.get(ScheduledDose, dose_id)
    if row is None:
        raise not_found()
    membership = await member(db, row.patient_id, user)
    if membership.role != RoleType.CAREGIVER:
        raise forbidden()
    await lock_patient(db, row.patient_id)
    await db.refresh(row, with_for_update=True)
    if row.version != payload.version:
        if (
            row.logged_by == user.id
            and row.status == payload.status
            and row.reason == payload.reason
        ):
            return dose_dto(row, membership)
        raise AppError(
            409, "DOSE_CHANGED", "Esta toma ya cambió. Actualiza el listado."
        )
    if row.status != "pending":
        raise AppError(
            409,
            "DOSE_FINAL",
            "La toma ya fue registrada o cancelada. No se sobrescribirá su historial.",
        )
    if utc(row.scheduled_at) > datetime.now(UTC):
        raise AppError(
            409,
            "DOSE_FUTURE",
            "No confirmes una administración antes del horario programado.",
        )
    row.status = payload.status
    row.reason = payload.reason
    row.logged_by = user.id
    row.logged_at = datetime.now(UTC)
    row.version += 1
    await db.commit()
    background_tasks.add_task(notify_agenda_changed, row.patient_id, medications=True)
    return dose_dto(row, membership)
