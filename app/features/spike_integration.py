"""Autorización, consentimiento e ingesta de wearables de AgeCare."""

from asyncio import get_running_loop, timeout, timeout_at
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
from fastapi import BackgroundTasks, APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from app.api.deps import get_current_user
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.features.spike_client import (
    PROVIDER, SIGNATURE_HEADER, WEBHOOK_MAX_BYTES, Notification, Sample, SpikeClient,
    SLEEP_KIND, SLEEP_PHASES, SleepSession, decode_notifications, sleep_minutes, user_signature, valid_signature,
)
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.spike import HealthConsent, ProviderEvent, WearableConnection
from app.models.user import User
from app.models.vital import VitalReading

SCOPE = "wearable_vitals"
EXTENDED_SCOPE = "wearable_sleep_oxygen"
EXTENDED_POLICY_VERSION = "spike-sleep-oxygen-v2"
# La persona mayor lleva el reloj y consiente por sí misma.
# Cada rol admitido indica si además exige ser titular de la ficha.
WEARABLE_ACCESS = {RoleType.ELDER: False}
PATH = "/patients/{patient_id}/wearable"


async def provider_enabled() -> Settings:
    settings = get_settings()
    if not settings.spike_enabled:
        raise AppError(404, "PROVIDER_DISABLED", "La integración de wearables está deshabilitada.")
    return settings


router = APIRouter(tags=["wearables"], dependencies=[Depends(provider_enabled)])


async def wearable_access(patient_id: UUID, db: AsyncSession, user: User, *, lock=True):
    membership = await member(db, patient_id, user, lock=lock)
    requires_owner = WEARABLE_ACCESS.get(membership.role)
    if requires_owner is None or (requires_owner and not membership.is_owner):
        raise forbidden()
    return membership


async def open_consent(db: AsyncSession, patient_id: UUID, scope: str = SCOPE) -> HealthConsent | None:
    return await db.scalar(select(HealthConsent).where(
        HealthConsent.patient_id == patient_id,
        HealthConsent.scope == scope,
        HealthConsent.revoked_at.is_(None),
    ))


def current_policy(consent: HealthConsent | None, settings: Settings) -> bool:
    return bool(
        consent is not None and consent.scope == SCOPE and consent.revoked_at is None
        and settings.consent_policy_version and consent.policy_version == settings.consent_policy_version
    )


async def close_consent(db: AsyncSession, consent: HealthConsent):
    now = datetime.now(timezone.utc)
    consent.revoked_at = now
    await db.execute(update(HealthConsent).where(
        HealthConsent.patient_id == consent.patient_id, HealthConsent.scope == EXTENDED_SCOPE,
        HealthConsent.revoked_at.is_(None),
    ).values(revoked_at=now))
    await db.execute(update(WearableConnection).where(
        WearableConnection.consent_id == consent.id,
        WearableConnection.status.in_(("pending", "active")),
    ).values(status="revoked", revoked_at=now))


async def open_connection(db: AsyncSession, patient_id: UUID, consent_id: UUID):
    return await db.scalar(select(WearableConnection).where(
        WearableConnection.patient_id == patient_id,
        WearableConnection.consent_id == consent_id,
        WearableConnection.provider == PROVIDER,
        WearableConnection.status.in_(("pending", "active")),
    ).order_by(
        (WearableConnection.status == "active").desc(), WearableConnection.linked_at.desc(),
    ).limit(1))


def require_policy(settings: Settings):
    if not settings.consent_policy_version:
        raise AppError(409, "CONSENT_POLICY_NOT_CONFIGURED", "La versión de consentimiento no está configurada.")


async def require_consent(db: AsyncSession, patient_id: UUID, settings: Settings):
    require_policy(settings)
    consent = await open_consent(db, patient_id)
    if not current_policy(consent, settings):
        raise AppError(409, "CONSENT_REQUIRED", "Se requiere un consentimiento vigente.")
    return consent


async def extended_consent(db: AsyncSession, patient_id: UUID):
    consent = await open_consent(db, patient_id, EXTENDED_SCOPE)
    return consent if consent and consent.policy_version == EXTENDED_POLICY_VERSION else None


class ExtendedConsentInput(BaseModel):
    policy_version: str


@router.post(PATH + "/extended-consent", dependencies=[Depends(simple_rate_limit(10, 60))])
async def grant_extended_consent(
    patient_id: UUID,
    payload: ExtendedConsentInput,
    settings: Settings = Depends(provider_enabled),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    membership = await wearable_access(patient_id, db, user)
    await require_consent(db, patient_id, settings)
    if payload.policy_version != EXTENDED_POLICY_VERSION:
        raise AppError(409, "CONSENT_REQUIRED", "Actualiza y revisa la autorización de sueño y oxígeno.")
    current = await open_consent(db, patient_id, EXTENDED_SCOPE)
    if current is None or current.policy_version != EXTENDED_POLICY_VERSION:
        now = datetime.now(timezone.utc)
        if current is not None:
            current.revoked_at = now
            await db.flush()
        db.add(HealthConsent(
            patient_id=patient_id, granted_by=user.id, granted_by_role=membership.role.value,
            scope=EXTENDED_SCOPE, policy_version=EXTENDED_POLICY_VERSION, granted_at=now,
        ))
        await db.commit()
    return {"consent": "granted", "policy_version": EXTENDED_POLICY_VERSION}


@router.post(PATH + "/consent", dependencies=[Depends(simple_rate_limit(10, 60))])
async def grant_consent(
    patient_id: UUID,
    settings: Settings = Depends(provider_enabled),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    membership = await wearable_access(patient_id, db, user)
    require_policy(settings)
    consent = await open_consent(db, patient_id)
    if not current_policy(consent, settings):
        if consent is not None:
            await close_consent(db, consent)
            await db.flush()
        db.add(HealthConsent(
            patient_id=patient_id, granted_by=user.id, granted_by_role=membership.role.value,
            scope=SCOPE, policy_version=settings.consent_policy_version,
            granted_at=datetime.now(timezone.utc),
        ))
        await db.commit()
    return {"consent": "granted", "policy_version": settings.consent_policy_version}


@router.delete(PATH + "/consent", status_code=204, dependencies=[Depends(simple_rate_limit(10, 60))])
async def revoke_consent(
    patient_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await wearable_access(patient_id, db, user)
    consent = await open_consent(db, patient_id)
    if consent is not None:
        await close_consent(db, consent)
        await db.commit()
    return Response(status_code=204)


@router.post(PATH, dependencies=[Depends(simple_rate_limit(10, 60))])
async def link(
    patient_id: UUID,
    settings: Settings = Depends(provider_enabled),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await wearable_access(patient_id, db, user)
    consent = await require_consent(db, patient_id, settings)
    connection = await open_connection(db, patient_id, consent.id)
    if connection is None:
        connection = WearableConnection(
            id=uuid4(), patient_id=patient_id, consent_id=consent.id, provider=PROVIDER,
            provider_user_id=str(uuid4()), status="pending", linked_by=user.id,
            linked_at=datetime.now(timezone.utc),
        )
        db.add(connection)
        await db.commit()
    return {"status": connection.status}


@router.get(PATH + "/status", dependencies=[Depends(simple_rate_limit(60, 60))])
async def connection_status(
    patient_id: UUID,
    response: Response,
    settings: Settings = Depends(provider_enabled),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await wearable_access(patient_id, db, user)
    consent = await open_consent(db, patient_id)
    granted = current_policy(consent, settings)
    connection = await open_connection(db, patient_id, consent.id) if granted else None
    state = connection.status if connection else "not_linked"
    if connection is None:
        previous = await db.scalar(select(WearableConnection.id).where(
            WearableConnection.patient_id == patient_id, WearableConnection.provider == PROVIDER,
        ).limit(1))
        if previous:
            state = "revoked"
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "status": state,
        "consent_granted": granted,
        "extended_policy_version": EXTENDED_POLICY_VERSION,
        "extended_consent_granted": granted and (await extended_consent(db, patient_id)) is not None,
        "last_sync_at": connection.last_sync_at if connection else None,
        "battery_pct": connection.battery_pct if connection else None,
    }


async def authorized_connection(
    patient_id: UUID,
    settings: Settings = Depends(provider_enabled),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await wearable_access(patient_id, db, user)
    consent = await require_consent(db, patient_id, settings)
    connection = await open_connection(db, patient_id, consent.id)
    if connection is None:
        raise AppError(409, "WEARABLE_NOT_LINKED", "Inicia la vinculación de un wearable.")
    return connection


@router.post(PATH + "/spike-connection", dependencies=[Depends(simple_rate_limit(5, 60))])
async def spike_connection(
    response: Response,
    connection: WearableConnection = Depends(authorized_connection),
    settings: Settings = Depends(provider_enabled),
    db: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "application_id": settings.spike_app_id,
        "end_user_id": connection.provider_user_id,
        "signature": user_signature(settings, connection.provider_user_id),
        **({"includes_sleep_oxygen": True} if await extended_consent(db, connection.patient_id) else {}),
    }


@router.post(PATH + "/spike-session", dependencies=[Depends(simple_rate_limit(5, 60))])
async def spike_session(
    response: Response,
    connection: WearableConnection = Depends(authorized_connection),
    settings: Settings = Depends(provider_enabled),
):
    """Ruta de compatibilidad. El SDK móvil de AgeCare usa spike-connection."""
    try:
        async with timeout(6), httpx.AsyncClient(trust_env=False) as http:
            token = await SpikeClient(settings, http).session_token(connection.provider_user_id)
    except TimeoutError:
        raise AppError(504, "PROVIDER_TIMEOUT", "Spike no respondió a tiempo.") from None
    response.headers["Cache-Control"] = "private, no-store"
    return {"access_token": token}


async def verified_events(request: Request, settings: Settings = Depends(provider_enabled)):
    supplied = request.headers.getlist(SIGNATURE_HEADER)
    signature = supplied[0] if len(supplied) == 1 else ""
    secret = settings.spike_webhook_secret.get_secret_value()
    if not signature or len(secret.strip()) < 32:
        raise AppError(401, "PROVIDER_SIGNATURE_INVALID", "Firma de webhook inválida.")
    raw = bytearray()
    try:
        async with timeout(5):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > WEBHOOK_MAX_BYTES:
                    raise AppError(413, "PROVIDER_BODY_TOO_LARGE", "El webhook supera el tamaño permitido.")
                raw.extend(chunk)
    except (TimeoutError, ClientDisconnect):
        raise AppError(400, "PROVIDER_BODY_INCOMPLETE", "No se recibió el webhook completo.") from None
    raw = bytes(raw)
    if not valid_signature(secret, signature, raw):
        raise AppError(401, "PROVIDER_SIGNATURE_INVALID", "Firma de webhook inválida.")
    return decode_notifications(raw)


async def connection_for_event(db: AsyncSession, event: Notification):
    match = (
        WearableConnection.provider == PROVIDER,
        WearableConnection.provider_user_id == event.provider_user_id,
    )
    # Mismo bloqueo que consentimiento, vinculación y simulador.
    patient_id = await db.scalar(select(Patient.id).join(
        WearableConnection, WearableConnection.patient_id == Patient.id,
    ).where(*match, Patient.archived_at.is_(None)).with_for_update(of=Patient))
    if patient_id is None:
        return None
    return await db.scalar(select(WearableConnection).where(*match))


def as_utc(value: datetime) -> datetime:
    # SQLite conserva la fecha de prueba como UTC sin zona.
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def store_samples(
    db: AsyncSession, connection: WearableConnection, samples: list[Sample], *, new_alerts=None,
) -> int:
    from app.features.clinical_alerts import alert_for_reading

    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    count = 0
    # Escritura acotada y por lotes. Una repetición conserva la primera muestra.
    for start in range(0, len(samples), 500):
        rows = [
            dict(
                id=uuid4(), patient_id=connection.patient_id, author_id=connection.linked_by,
                client_id=uuid4(), type=sample.kind, value=sample.value, unit=sample.unit,
                measured_at=sample.measured_at.astimezone(timezone.utc), source="wearable",
                provider=PROVIDER,
            )
            for sample in samples[start:start + 500]
        ]
        inserted = await db.execute(insert(VitalReading.__table__).values(rows).on_conflict_do_nothing(
            index_elements=["patient_id", "type", "measured_at", "source"],
        ).returning(VitalReading.id, VitalReading.patient_id, VitalReading.type,
                    VitalReading.value, VitalReading.source))
        for row in inserted.mappings():
            count += 1
            if await alert_for_reading(db, SimpleNamespace(**row)) and new_alerts is not None:
                new_alerts.add(row["patient_id"])
    return count


async def store_sleeps(db: AsyncSession, connection: WearableConnection, sessions: list[SleepSession]) -> int:
    inserted = 0
    for session in sessions:
        metrics = session.metrics or {}
        duration = sleep_minutes(metrics.get(SLEEP_KIND)) or sleep_minutes(session.duration)
        if duration is None:
            continue
        phases = {
            phase: minutes for phase in SLEEP_PHASES
            if (minutes := sleep_minutes(metrics.get(f"{SLEEP_KIND}_{phase}"), include_zero=True)) is not None
        }
        stage_totals = {}
        for stage in session.stages or []:
            phase = stage.get("stage")
            minutes = sleep_minutes(stage.get("duration"), include_zero=True)
            if phase in SLEEP_PHASES and minutes is not None:
                stage_totals[phase] = stage_totals.get(phase, 0) + minutes
        for phase, minutes in stage_totals.items():
            if minutes <= 24 * 60:
                phases.setdefault(phase, minutes)
        start = as_utc(session.start_at_timestamp)
        end = as_utc(session.end_at_timestamp)
        modified = as_utc(session.modified_at).isoformat() if session.modified_at else None
        client_id = uuid5(NAMESPACE_URL, f"{connection.id}:sleep:{session.key}")
        record_ids = set(session.record_ids or ())
        # Las filas de etapa 2 conservan solo el UUID derivado, no los IDs de Spike.
        legacy_ids = {uuid5(NAMESPACE_URL, f"{connection.id}:sleep:{key}")
                      for key in record_ids | {start.isoformat()}}
        candidates = (await db.scalars(select(VitalReading).where(
            VitalReading.patient_id == connection.patient_id,
            VitalReading.type == SLEEP_KIND, VitalReading.source == "wearable",
            or_(VitalReading.client_id.in_(legacy_ids | {client_id}),
                VitalReading.measured_at.between(start - timedelta(days=1), end + timedelta(days=1))),
        ))).all()
        rows = []
        for candidate in candidates:
            meta = candidate.meta or {}
            if meta.get("sleep_provider_slug") not in (None, session.provider_slug):
                continue
            previous_ids = set(meta.get("sleep_record_ids", ()))
            if (candidate.client_id == client_id or as_utc(candidate.measured_at) == end
                    or (not previous_ids and candidate.client_id in legacy_ids)
                    or record_ids.intersection(previous_ids)
                    or (not (previous_ids and record_ids) and meta.get("sleep_start_at") == start.isoformat())):
                rows.append(candidate)
        # Si un cambio de hora colisiona con otra sesión existente, preserva ambas.
        if len(rows) > 1:
            continue
        row = next(iter(rows), None)
        previous = (row.meta or {}).get("sleep_modified_at") if row else None
        if previous and (modified is None or modified < previous):
            continue
        if row is None:
            row = VitalReading(patient_id=connection.patient_id, author_id=connection.linked_by,
                               client_id=client_id, type=SLEEP_KIND, source="wearable", provider=PROVIDER)
            db.add(row)
            inserted += 1
        previous_ids = (row.meta or {}).get("sleep_record_ids", ())
        row.value, row.unit, row.measured_at = duration, "min", end
        row.meta = {
            "sleep_stages": phases, "sleep_modified_at": modified,
            "sleep_start_at": start.isoformat(), "sleep_provider_slug": session.provider_slug,
            "sleep_record_ids": sorted(record_ids) + sorted(set(previous_ids) - record_ids)[:100 - len(record_ids)],
        }
        await db.flush()
    return inserted


async def activate_connection(db: AsyncSession, connection: WearableConnection, provider: str) -> bool:
    active = await db.scalar(select(WearableConnection.id).where(
        WearableConnection.patient_id == connection.patient_id, WearableConnection.status == "active",
    ).limit(1))
    if active is not None:
        return False
    connection.status = "active"
    connection.provider_slug = provider
    return True


@router.post(PATH + "/sync", dependencies=[Depends(simple_rate_limit(3, 60))])
async def sync(
    patient_id: UUID,
    tasks: BackgroundTasks,
    settings: Settings = Depends(provider_enabled),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    deadline = get_running_loop().time() + 20
    await wearable_access(patient_id, db, user, lock=False)
    consent = await require_consent(db, patient_id, settings)
    connection = await open_connection(db, patient_id, consent.id)
    if connection is None:
        raise AppError(409, "WEARABLE_NOT_LINKED", "Inicia la vinculación de un wearable.")

    now = datetime.now(timezone.utc)
    earliest = max(as_utc(consent.granted_at), as_utc(connection.linked_at), now - timedelta(hours=72))
    extension = await extended_consent(db, patient_id)
    extension_id = extension.id if extension else None
    start = earliest
    if connection.last_sync_at:
        start = max(start, as_utc(connection.last_sync_at) - timedelta(hours=24))
    user_id, connection_id = user.id, connection.id
    provider_user_id, provider_slug = connection.provider_user_id, connection.provider_slug
    # Libera la sesión de lectura antes del tráfico externo. No toma el bloqueo de la ficha aún.
    await db.rollback()

    try:
        async with timeout_at(deadline), httpx.AsyncClient(trust_env=False, timeout=5) as http:
            provider, samples, sleeps = await SpikeClient(settings, http).pull_samples(
                provider_user_id, provider_slug, start, now,
                extended_start=earliest if extension_id else None, deadline=deadline,
            )
    except TimeoutError:
        raise AppError(504, "PROVIDER_TIMEOUT", "Spike no respondió a tiempo.") from None

    try:
        async with timeout_at(deadline):
            current_user = await db.get(User, user_id)
            if current_user is None:
                raise forbidden()
            connection = await authorized_connection(patient_id, settings, db, current_user)
            if connection.id != connection_id or (provider and connection.provider_slug not in (None, provider)):
                raise AppError(409, "WEARABLE_NOT_LINKED", "La vinculación del wearable cambió. Vuelve a sincronizar.")
            if provider is None:
                return {"status": connection.status, "inserted": 0}
            if connection.status == "pending" and not await activate_connection(db, connection, provider):
                raise AppError(409, "WEARABLE_NOT_LINKED", "La vinculación del wearable cambió. Vuelve a sincronizar.")
            new_alerts = set()
            active_extension = await extended_consent(db, patient_id) if extension_id else None
            extension_matches = active_extension is not None and active_extension.id == extension_id
            if not extension_matches:
                samples = [sample for sample in samples if sample.kind != "spo2"]
            inserted = await store_samples(db, connection, samples, new_alerts=new_alerts)
            if extension_matches and sleeps:
                try:
                    async with db.begin_nested():
                        sleep_inserted = await store_sleeps(db, connection, sleeps)
                except IntegrityError:
                    # El resto de la sincronización puede confirmarse aunque Spike corrija una sesión en conflicto.
                    pass
                else:
                    inserted += sleep_inserted
            if connection.last_sync_at is None or as_utc(connection.last_sync_at) < now:
                connection.last_sync_at = now
            status = connection.status
            await db.commit()
    except (TimeoutError, SQLAlchemyError):
        # Los parámetros de la escritura pueden incluir valores de salud.
        raise AppError(503, "PROVIDER_INGEST_UNAVAILABLE", "La sincronización del reloj no está disponible.") from None
    if new_alerts:
        from app.jobs.dose_alerts import dispatch_pending
        tasks.add_task(dispatch_pending)
    return {"status": status, "inserted": inserted}


async def apply_event(db: AsyncSession, event: Notification, client: SpikeClient, now: datetime, *, new_alerts=None):
    if event.action == "ignore":
        return "ignored"
    connection = await connection_for_event(db, event)
    if connection is None or connection.status == "revoked" or event.timestamp < as_utc(connection.linked_at):
        return "ignored"
    consent = await db.get(HealthConsent, connection.consent_id)
    if not current_policy(consent, client.settings):
        return "ignored"
    # Una conexión AgeCare se vincula al primer proveedor confirmado para el ID opaco.
    if connection.status == "pending" and event.action == "activate":
        if await activate_connection(db, connection, event.provider_slug):
            return "processed"
    matches_provider = connection.provider_slug == event.provider_slug
    if event.action == "revoke" and (matches_provider or connection.status == "pending"):
        connection.status = "revoked"
        connection.revoked_at = now
        return "processed"
    if event.action != "read" or connection.status != "active" or not matches_provider:
        return "ignored"

    if "spo2" in event.metrics and not await extended_consent(db, connection.patient_id):
        event = event.model_copy(update={"metrics": [kind for kind in event.metrics if kind != "spo2"]})
    samples = await client.samples(event, max(as_utc(consent.granted_at), as_utc(connection.linked_at)))
    if samples:
        await store_samples(db, connection, samples, new_alerts=new_alerts)
        connection.last_sync_at = now
    return "processed" if samples else "ignored"


@router.post("/integrations/spike/webhook", dependencies=[Depends(simple_rate_limit(120, 60))])
async def webhook(
    tasks: BackgroundTasks,
    events: list[Notification] = Depends(verified_events),
    settings: Settings = Depends(provider_enabled),
    db: AsyncSession = Depends(get_db),
):
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    new_alerts = set()
    try:
        async with timeout(20), httpx.AsyncClient(trust_env=False, timeout=5) as http:
            client = SpikeClient(settings, http)
            for event in events:
                now = datetime.now(timezone.utc)
                event_id = await db.scalar(
                    insert(ProviderEvent.__table__).values(
                        id=uuid4(), provider=PROVIDER, event_id=event.key,
                        received_at=now, status="received",
                    ).on_conflict_do_nothing(index_elements=["event_id"]).returning(ProviderEvent.id)
                )
                if event_id is not None:
                    state = await apply_event(db, event, client, now, new_alerts=new_alerts)
                    await db.execute(update(ProviderEvent).where(
                        ProviderEvent.id == event_id,
                    ).values(status=state))
                await db.commit()
    except (TimeoutError, SQLAlchemyError):
        # La excepción original puede incluir parámetros SQL con valores de salud.
        raise AppError(503, "PROVIDER_INGEST_UNAVAILABLE", "La recepción del webhook no está disponible.") from None
    if new_alerts:
        from app.jobs.dose_alerts import dispatch_pending
        tasks.add_task(dispatch_pending)
    return {"received": True}
