"""Local/server loop; durable alerts survive restarts and repeated runs."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from sqlalchemy import exists, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from app.core import database
from app.core.config import get_settings
from app.features.push import notify_members
from app.models.dose_alert import DoseAlert
from app.models.medication import ScheduledDose
from app.models.patient import Patient

log = logging.getLogger(__name__)


async def detect_due(*, sessions=None, now=None):
    if not get_settings().dose_alerts_enabled:
        return 0
    sessions = sessions or database.AsyncSessionLocal
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('An aware timestamp is required')
    now = now.astimezone(timezone.utc)
    settings = get_settings()
    cutoff = now - timedelta(minutes=settings.dose_alert_tolerance_minutes)
    oldest = now - timedelta(hours=settings.dose_alert_max_age_hours)
    created = 0
    async with sessions() as db:
        rows = list(await db.scalars(select(ScheduledDose).join(Patient, Patient.id == ScheduledDose.patient_id).where(
            Patient.archived_at.is_(None), ScheduledDose.status == 'pending', ScheduledDose.scheduled_at <= cutoff,
            ScheduledDose.scheduled_at >= oldest,
            ~exists(select(DoseAlert.id).where(DoseAlert.dose_id == ScheduledDose.id)))
            .order_by(ScheduledDose.scheduled_at, ScheduledDose.id).limit(200)
            .with_for_update(of=ScheduledDose, skip_locked=True)))
        insert = sqlite_insert if db.get_bind().dialect.name == 'sqlite' else pg_insert
        for dose in rows:
            result = await db.scalar(insert(DoseAlert).values(id=uuid4(), patient_id=dose.patient_id,
                dose_id=dose.id, detected_at=now).on_conflict_do_nothing(index_elements=['dose_id']).returning(DoseAlert.id))
            created += int(result is not None)
        await db.commit()
    return created


async def dispatch_pending(*, sessions=None, now=None, notify=None):
    if not get_settings().dose_alerts_enabled:
        return
    sessions, notify = sessions or database.AsyncSessionLocal, notify or notify_members
    now = now or datetime.now(timezone.utc)
    # A restart after alert creation still picks up its unattempted generic push.
    async with sessions() as db:
        pending = list(await db.execute(select(DoseAlert.id, DoseAlert.patient_id, DoseAlert.kind).join(Patient).where(
            Patient.archived_at.is_(None), DoseAlert.attended_at.is_(None), DoseAlert.push_attempted_at.is_(None))
            .order_by(DoseAlert.detected_at, DoseAlert.id).limit(200)))
    circles = set()
    for ident, patient, kind in pending:
        async with sessions() as db:
            claimed = await db.scalar(update(DoseAlert).where(DoseAlert.id == ident, DoseAlert.push_attempted_at.is_(None),
                DoseAlert.attended_at.is_(None)).values(push_attempted_at=now).returning(DoseAlert.id))
            await db.commit()
        if claimed is not None:
            circles.add((patient, kind))
    for patient, kind in circles:
        try:
            async with asyncio.timeout(20):
                await notify(patient, None, 'dose_alerts.read', kind)
        except Exception:
            log.warning('Dose alert push attempt failed')


async def run_once(*, sessions=None, now=None, notify=None):
    created = await detect_due(sessions=sessions, now=now)
    await dispatch_pending(sessions=sessions, now=now, notify=notify)
    return created


async def _loop(action):
    while True:
        try:
            await action()
        except Exception:
            log.warning('Dose alert background cycle failed')
        await asyncio.sleep(get_settings().dose_alert_poll_seconds)


async def run_periodically():
    # Provider delays cannot postpone the next database detection cycle.
    await asyncio.gather(_loop(detect_due), _loop(dispatch_pending))


if __name__ == '__main__':
    asyncio.run(run_once())
