"""Autorización, consentimiento e ingesta de wearables de AgeCare."""

from asyncio import get_running_loop, timeout, timeout_at
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
from fastapi import BackgroundTasks, APIRouter, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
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
    decode_notifications, user_signature, valid_signature,
)
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.spike import HealthConsent, ProviderEvent, WearableConnection
from app.models.user import User
from app.models.vital import VitalReading

SCOPE = "wearable_vitals"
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


async def open_consent(db: AsyncSession, patient_id: UUID) -> HealthConsent | None:
    return await db.scalar(select(HealthConsent).where(
        HealthConsent.patient_id == patient_id,
        HealthConsent.scope == SCOPE,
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
):
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "application_id": settings.spike_app_id,
        "end_user_id": connection.provider_user_id,
        "signature": user_signature(settings, connection.provider_user_id),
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
    start = max(as_utc(consent.granted_at), as_utc(connection.linked_at), now - timedelta(hours=72))
    if connection.last_sync_at:
        start = max(start, as_utc(connection.last_sync_at) - timedelta(hours=24))
    user_id, connection_id = user.id, connection.id
    provider_user_id, provider_slug = connection.provider_user_id, connection.provider_slug
    # Libera la sesión de lectura antes del tráfico externo. No toma el bloqueo de la ficha aún.
    await db.rollback()

    try:
        async with timeout_at(deadline), httpx.AsyncClient(trust_env=False, timeout=5) as http:
            provider, samples = await SpikeClient(settings, http).pull_samples(
                provider_user_id, provider_slug, start, now,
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
            inserted = await store_samples(db, connection, samples, new_alerts=new_alerts)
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
