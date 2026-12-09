"""Assisted elder pairing and session revocation."""
import hmac
import logging
import re
import secrets
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from ipaddress import IPv6Address, ip_address
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, not_found, rate_limited
from app.core.security import hash_password
from app.features.auth.schemas import LoginResponse
from app.features.auth.sessions import issue, request_origin, session_metadata, utc
from app.models.elder_pairing import ElderDevicePairing, ElderPairing
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.product import PushSubscription, RefreshSession
from app.models.mobile_notices import DeviceToken, ReminderSyncCredential
from app.models.user import User

logger = logging.getLogger("agecare.elder_pairing")
_PATH = "/patients/{patient_id}/elder-pairings"
_QR = re.compile(r"[A-Za-z0-9_-]{43}")
_SHORT = re.compile(r"[0-9]{12}")
_KEY_LABEL = b"agecare/elder-pairing/v1"
_DUMMY_DIGEST = "0" * 64


async def _enabled() -> None:
    if not get_settings().elder_pairing_enabled:
        raise AppError(404, "PAIRING_DISABLED", "La vinculación por código no está disponible.")


router = APIRouter(tags=["elder-pairings"], dependencies=[Depends(_enabled)])


class PairingCreated(BaseModel):
    pairing_id: UUID
    link: str
    short_code: str
    expires_at: datetime


class PairingStatus(BaseModel):
    status: Literal["none", "pending", "expired", "redeemed"]
    expires_at: datetime | None = None
    redeemed_at: datetime | None = None


class RedeemPairing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: SecretStr
    device_label: str | None = Field(default=None, max_length=40)


class PairingSession(LoginResponse):
    # The reserved .invalid identifier is deliberately non-deliverable.
    email: str


def _canonical_ip(value: str) -> str | None:
    try:
        address = ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(address, IPv6Address):
        # Keep one bucket for IPv4-mapped addresses and ignore IPv6 zone IDs.
        address = address.ipv4_mapped or IPv6Address(address.packed)
    return address.compressed


def _client_key(request: Request) -> str:
    if get_settings().elder_pairing_trust_forwarded_for:
        for header in request.headers.getlist("x-forwarded-for"):
            for hop in header.split(","):
                if address := _canonical_ip(hop):
                    return address
    peer = _canonical_ip(request.client.host) if request.client else None
    return peer or "unknown"


@dataclass
class _Attempts:
    touched_at: float
    hits: deque[float] = field(default_factory=deque)
    failures: int = 0
    last_failure: float | None = None
    blocked_until: float = 0


class _RedeemThrottle:
    """Process-local time windows. Drop idle entries and bound total memory."""

    block_seconds = 300
    capacity = 4096

    def __init__(self, per_minute: int = 10):
        self.per_minute = per_minute
        self.buckets: dict[str, _Attempts] = {}
        self.next_cleanup = 0.0

    def begin(self, request: Request) -> _Attempts:
        key = _client_key(request)
        now = monotonic()
        if now >= self.next_cleanup:
            self.buckets = {
                ip: state for ip, state in self.buckets.items()
                if state.touched_at + self.block_seconds > now or state.blocked_until > now
            }
            self.next_cleanup = now + 60

        state = self.buckets.get(key)
        if state is None:
            if len(self.buckets) >= self.capacity:
                self._deny()
            state = self.buckets[key] = _Attempts(now)
        while state.hits and state.hits[0] <= now - 60:
            state.hits.popleft()
        if len(state.hits) >= self.per_minute:
            self._deny()
        state.hits.append(now)
        state.touched_at = now
        return state

    def failed(self, state: _Attempts) -> None:
        now = monotonic()
        # The failure penalty applies only after checking the credential.
        # A valid credential still needs a slot in the hard minute window.
        if state.blocked_until > now:
            self._deny()
        if state.last_failure is None or state.last_failure <= now - self.block_seconds:
            state.failures = 0
        state.last_failure = state.touched_at = now
        state.failures += 1
        if state.failures == 5:
            state.blocked_until = now + self.block_seconds

    @staticmethod
    def _deny() -> None:
        logger.info("elder_pairing_rate_limited")
        raise rate_limited("Demasiados intentos. Espera unos minutos antes de volver a intentar.")


_redeem_throttle = _RedeemThrottle()
_device_throttle = _RedeemThrottle()
_claim_throttle = _RedeemThrottle()
_poll_throttle = _RedeemThrottle(per_minute=60)


async def _start_redeem_attempt(request: Request) -> _Attempts:
    return _redeem_throttle.begin(request)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _pairing_key() -> bytes:
    settings = get_settings()
    pepper = settings.pairing_pepper.get_secret_value()
    if pepper:
        return pepper.encode()
    return hmac.digest(settings.jwt_secret.encode(), _KEY_LABEL, "sha256")


def _digest(key: bytes, kind: str, value: str) -> str:
    return hmac.digest(key, kind.encode() + b"\0" + value.encode(), "sha256").hex()


def _invalid(state: _Attempts) -> AppError:
    _redeem_throttle.failed(state)
    logger.info("elder_pairing_rejected")
    return AppError(400, "INVALID_PAIRING", "Código inválido o vencido")


async def require_pairing_owner(db: AsyncSession, patient_id: UUID, user: User, *, lock: bool) -> None:
    """Same 404 for missing, archived or foreign records. Never lock foreign rows."""
    if user.profile_role != RoleType.FAMILY or user.account_kind != "standard":
        raise not_found()
    owns = select(PatientMember.id).where(
        PatientMember.patient_id == Patient.id,
        PatientMember.user_id == user.id,
        PatientMember.role == RoleType.FAMILY,
        PatientMember.is_owner.is_(True),
    ).exists()
    statement = select(Patient.id).where(Patient.id == patient_id, Patient.archived_at.is_(None), owns)
    if lock:
        statement = statement.with_for_update(of=Patient)
    if await db.scalar(statement) is None:
        raise not_found()


async def cancel_active_pairing(db: AsyncSession, patient_id: UUID, now: datetime) -> None:
    """Caller holds the patient lock. Expired codes also occupy the partial index."""
    await db.execute(update(ElderPairing).where(
        ElderPairing.patient_id == patient_id,
        ElderPairing.redeemed_at.is_(None),
        ElderPairing.cancelled_at.is_(None),
    ).values(cancelled_at=now))


async def revoke_elder_sessions(
    db: AsyncSession, user_id: UUID, now: datetime, *, superseded: bool = False,
) -> None:
    """Caller holds User FOR UPDATE, like refresh, logout and pairing."""
    await db.execute(update(ElderDevicePairing).where(
        ElderDevicePairing.created_elder_id == user_id, ElderDevicePairing.status == "claimed",
    ).values(status="expired"))
    await db.execute(update(RefreshSession).where(
        RefreshSession.user_id == user_id, RefreshSession.revoked_at.is_(None),
    ).values(revoked_at=now, superseded=superseded))
    await db.execute(delete(PushSubscription).where(PushSubscription.user_id == user_id))
    await db.execute(delete(DeviceToken).where(DeviceToken.user_id == user_id))
    await db.execute(delete(ReminderSyncCredential).where(ReminderSyncCredential.user_id == user_id))


async def _enforce_creation_limits(db: AsyncSession, patient_id: UUID, user_id: UUID) -> None:
    # The same owner's requests for different patients also serialize here.
    if await db.scalar(select(User.id).where(
        User.id == user_id, User.profile_role == RoleType.FAMILY, User.account_kind == "standard",
    ).with_for_update(of=User)) is None:
        raise not_found()

    # Recompute after acquiring both locks so the rolling hour is current.
    cutoff = _now() - timedelta(hours=1)
    for criterion, device_criterion in (
        (ElderPairing.created_by == user_id, ElderDevicePairing.claimed_by == user_id),
        (ElderPairing.patient_id == patient_id, ElderDevicePairing.patient_id == patient_id),
    ):
        count = await db.scalar(select(func.count()).select_from(ElderPairing).where(
            criterion, ElderPairing.created_at > cutoff,
        ))
        device_count = await db.scalar(select(func.count()).select_from(ElderDevicePairing).where(
            device_criterion, ElderDevicePairing.claimed_at > cutoff,
        ))
        if count + device_count >= 5:
            raise rate_limited("Ya generaste cinco códigos en una hora. Intenta más tarde.")


async def _insert_pairing(
    db: AsyncSession, patient_id: UUID, user_id: UUID, now: datetime, expires_at: datetime
) -> tuple[ElderPairing, str, str]:
    key = _pairing_key()
    for _ in range(4):
        secret = secrets.token_urlsafe(32)
        short_code = f"{secrets.randbelow(10**12):012d}"
        qr_hash = _digest(key, "qr", secret)
        short_hash = _digest(key, "short", short_code)
        pairing = ElderPairing(
            patient_id=patient_id, created_by=user_id, secret_hash=qr_hash,
            short_hash=short_hash, created_at=now, expires_at=expires_at,
        )
        try:
            async with db.begin_nested():
                db.add(pairing)
                await db.flush()
        except IntegrityError:
            collision = await db.scalar(select(ElderPairing.id).where(or_(
                ElderPairing.secret_hash == qr_hash, ElderPairing.short_hash == short_hash,
            )).limit(1))
            if collision is None:
                raise
        else:
            return pairing, secret, short_code
    raise AppError(503, "PAIRING_UNAVAILABLE", "No pudimos generar un código. Intenta de nuevo.")


@router.post(_PATH, status_code=201, response_model=PairingCreated)
async def create_pairing(
    patient_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> PairingCreated:
    await require_pairing_owner(db, patient_id, user, lock=True)
    await _enforce_creation_limits(db, patient_id, user.id)
    now = _now()
    expires_at = now + timedelta(minutes=get_settings().elder_pairing_ttl_minutes)
    await cancel_active_pairing(db, patient_id, now)
    pairing, secret, short_code = await _insert_pairing(db, patient_id, user.id, now, expires_at)
    await db.commit()
    logger.info("elder_pairing_created pairing_id=%s", pairing.id)
    response.headers["Cache-Control"] = "no-store"
    return PairingCreated(
        pairing_id=pairing.id, link=f"agecare://pair?c={secret}", short_code=short_code, expires_at=expires_at,
    )


@router.get(_PATH + "/current", response_model=PairingStatus)
async def current_pairing(
    patient_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> PairingStatus:
    await require_pairing_owner(db, patient_id, user, lock=False)
    latest = (await db.execute(select(
        ElderPairing.expires_at, ElderPairing.redeemed_at, ElderPairing.cancelled_at,
    ).where(ElderPairing.patient_id == patient_id)
        .order_by(ElderPairing.created_at.desc(), ElderPairing.id.desc()).limit(1))).one_or_none()
    response.headers["Cache-Control"] = "no-store"
    if latest is None or latest.cancelled_at is not None:
        return PairingStatus(status="none")
    expires_at = utc(latest.expires_at)
    if latest.redeemed_at is not None:
        return PairingStatus(status="redeemed", expires_at=expires_at, redeemed_at=utc(latest.redeemed_at))
    return PairingStatus(status="expired" if expires_at <= _now() else "pending", expires_at=expires_at)


@router.delete(_PATH + "/current", status_code=204)
async def delete_pairing(
    patient_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
) -> Response:
    await require_pairing_owner(db, patient_id, user, lock=True)
    await cancel_active_pairing(db, patient_id, _now())
    await db.commit()
    logger.info("elder_pairing_cancelled")
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


async def _find_pairing(db: AsyncSession, code: str, state: _Attempts):
    if _SHORT.fullmatch(code):
        kind, column = "short", ElderPairing.short_hash
    elif _QR.fullmatch(code):
        kind, column = "qr", ElderPairing.secret_hash
    else:
        raise _invalid(state)

    digest = _digest(_pairing_key(), kind, code)
    candidate = (await db.execute(select(
        ElderPairing.id, ElderPairing.patient_id, column.label("digest"),
    ).join(Patient, Patient.id == ElderPairing.patient_id).where(
        column == digest,
        ElderPairing.redeemed_at.is_(None),
        ElderPairing.cancelled_at.is_(None),
        ElderPairing.expires_at > _now(),
        Patient.archived_at.is_(None),
    ))).one_or_none()
    if not hmac.compare_digest(candidate.digest if candidate else _DUMMY_DIGEST, digest) or candidate is None:
        raise _invalid(state)

    # The patient is the common lock with creation, archive, removal and
    # acceptance of existing email invitations.
    patient = (await db.execute(select(Patient.id, Patient.full_name).where(
        Patient.id == candidate.patient_id, Patient.archived_at.is_(None),
    ).with_for_update(of=Patient))).one_or_none()
    if patient is None:
        raise _invalid(state)
    pairing = await db.scalar(select(ElderPairing).where(
        ElderPairing.id == candidate.id,
        ElderPairing.redeemed_at.is_(None),
        ElderPairing.cancelled_at.is_(None),
    ).with_for_update(of=ElderPairing))
    if pairing is None or utc(pairing.expires_at) <= _now():
        raise _invalid(state)
    if not hmac.compare_digest(getattr(pairing, column.key), digest):
        raise _invalid(state)
    return patient, pairing


def _elder_already_linked() -> AppError:
    return AppError(409, "ELDER_ALREADY_LINKED", "La ficha ya está vinculada a una cuenta de adulto mayor.")


async def _pairing_account(db: AsyncSession, patient, now: datetime):
    members = (await db.scalars(select(PatientMember.user_id).where(
        PatientMember.patient_id == patient.id, PatientMember.role == RoleType.ELDER,
    ).limit(2))).all()
    if members:
        if len(members) != 1:
            raise _elder_already_linked()
        account = (await db.execute(select(User.id, User.email, User.account_kind, User.profile_role).where(
            User.id == members[0],
        ).with_for_update(of=User))).one()
        if account.account_kind != "assisted" or account.profile_role != RoleType.ELDER:
            raise _elder_already_linked()
        await revoke_elder_sessions(db, account.id, now, superseded=True)
        return account.id, account.email, True

    user_id = uuid4()
    email = f"elder-{user_id.hex}@assisted.agecare.invalid"
    password_hash = await run_in_threadpool(hash_password, secrets.token_urlsafe(32))
    db.add(User(
        id=user_id, full_name=patient.full_name, email=email, password_hash=password_hash,
        profile_role=RoleType.ELDER, email_verified=False, account_kind="assisted",
    ))
    await db.flush()
    db.add(PatientMember(patient_id=patient.id, user_id=user_id, role=RoleType.ELDER, is_owner=False))
    return user_id, email, False


@router.post("/elder-pairings/redeem", response_model=PairingSession)
async def redeem_pairing(
    payload: RedeemPairing, request: Request, response: Response, db: AsyncSession = Depends(get_db),
    state: _Attempts = Depends(_start_redeem_attempt),
) -> PairingSession:
    origin = request_origin(request)
    patient, pairing = await _find_pairing(db, payload.code.get_secret_value(), state)
    user_id, email, reconnected = await _pairing_account(db, patient, _now())

    now = _now()
    if utc(pairing.expires_at) <= now:
        raise _invalid(state)
    pairing.redeemed_at = now
    pairing.redeemed_by = user_id
    # issue() commits all pairing, account, membership and session changes together.
    access, refresh = await issue(db, user_id, origin)
    state.failures = 0
    state.last_failure = None
    logger.info("elder_pairing_redeemed pairing_id=%s reconnect=%s", pairing.id, reconnected)
    response.headers["Cache-Control"] = "no-store"
    return PairingSession(
        user_id=user_id, session_id=session_metadata(access)["session_id"], email=email,
        role=None, access_token=access, refresh_token=refresh, profile_role=RoleType.ELDER,
        email_verified=False,
    )


class DeviceCreated(BaseModel):
    qr_link: str
    short_code: str
    poll_token: str
    expires_at: datetime


class ClaimDevice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_code: SecretStr


class PollDevice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    poll_token: SecretStr


class DeviceState(BaseModel):
    status: Literal["pending", "expired", "consumed"]


class DeviceSession(PairingSession):
    status: Literal["claimed"] = "claimed"


@router.post("/elder-pairings/device", status_code=201, response_model=DeviceCreated)
async def start_device(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    _device_throttle.begin(request)
    now = _now()
    expires = now + timedelta(minutes=get_settings().elder_pairing_ttl_minutes)
    key = _pairing_key()
    for _ in range(4):
        claim, poll = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        short = f"{secrets.randbelow(10**12):012d}"
        row = ElderDevicePairing(
            claim_hash=_digest(key, "device-claim", claim), poll_hash=_digest(key, "device-poll", poll),
            short_hash=_digest(key, "device-short", short), created_at=now, expires_at=expires,
        )
        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        except IntegrityError:
            if await db.scalar(select(ElderDevicePairing.id).where(or_(
                ElderDevicePairing.claim_hash == row.claim_hash, ElderDevicePairing.poll_hash == row.poll_hash,
                ElderDevicePairing.short_hash == row.short_hash,
            )).limit(1)) is None:
                raise
            continue
        await db.commit()
        response.headers["Cache-Control"] = "no-store"
        return DeviceCreated(qr_link=f"agecare://elder-join?c={claim}", short_code=short,
                             poll_token=poll, expires_at=expires)
    raise AppError(503, "PAIRING_UNAVAILABLE", "No pudimos generar un código. Intenta de nuevo.")


def _invalid_device(throttle: _RedeemThrottle, state: _Attempts) -> AppError:
    throttle.failed(state)
    return AppError(400, "INVALID_PAIRING", "Código inválido o vencido")


@router.post(_PATH + "/claim")
async def claim_device(
    patient_id: UUID, payload: ClaimDevice, request: Request, response: Response,
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
) -> dict[str, str]:
    state = _claim_throttle.begin(request)
    await require_pairing_owner(db, patient_id, user, lock=True)
    code = payload.claim_code.get_secret_value()
    if _SHORT.fullmatch(code):
        column, kind = ElderDevicePairing.short_hash, "device-short"
    elif _QR.fullmatch(code):
        column, kind = ElderDevicePairing.claim_hash, "device-claim"
    else:
        raise _invalid_device(_claim_throttle, state)
    row = await db.scalar(select(ElderDevicePairing).where(
        column == _digest(_pairing_key(), kind, code), ElderDevicePairing.status == "pending",
    ).with_for_update())
    if row is None or utc(row.expires_at) <= _now():
        raise _invalid_device(_claim_throttle, state)
    await _enforce_creation_limits(db, patient_id, user.id)
    patient = await db.get(Patient, patient_id)
    elder_id, _, _ = await _pairing_account(db, patient, _now())
    now = _now()
    if utc(row.expires_at) <= now:
        raise _invalid_device(_claim_throttle, state)
    await cancel_active_pairing(db, patient_id, now)
    row.status, row.claimed_at = "claimed", now
    row.patient_id, row.created_elder_id = patient_id, elder_id
    row.claimed_by = user.id
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"message": "Adulto mayor añadido al círculo"}


@router.post("/elder-pairings/device/poll", response_model=DeviceSession | DeviceState)
async def poll_device(
    payload: PollDevice, request: Request, response: Response, db: AsyncSession = Depends(get_db),
):
    state = _poll_throttle.begin(request)
    token = payload.poll_token.get_secret_value()
    if not _QR.fullmatch(token):
        raise _invalid_device(_poll_throttle, state)
    lookup = ElderDevicePairing.poll_hash == _digest(_pairing_key(), "device-poll", token)
    snapshot = (await db.execute(select(
        ElderDevicePairing.patient_id, ElderDevicePairing.status, ElderDevicePairing.expires_at,
    ).where(lookup))).one_or_none()
    if snapshot is None:
        raise _invalid_device(_poll_throttle, state)
    response.headers["Cache-Control"] = "no-store"
    if snapshot.status == "pending" and utc(snapshot.expires_at) > _now():
        return DeviceState(status="pending")
    if snapshot.status in ("consumed", "expired"):
        return DeviceState(status=snapshot.status)

    # Serialize with removal, archive and reconnection before locking the grant.
    active_patient = None
    if snapshot.patient_id is not None:
        active_patient = await db.scalar(select(Patient.id).where(
            Patient.id == snapshot.patient_id, Patient.archived_at.is_(None),
        ).with_for_update())
    row = await db.scalar(select(ElderDevicePairing).where(lookup).with_for_update())
    if row is None:
        raise _invalid_device(_poll_throttle, state)
    if row.status in ("consumed", "expired"):
        return DeviceState(status=row.status)
    now = _now()
    email = None
    if active_patient and row.status == "claimed" and utc(row.expires_at) > now:
        email = await db.scalar(select(User.email).join(PatientMember, PatientMember.user_id == User.id).where(
            User.id == row.created_elder_id, User.account_kind == "assisted", User.profile_role == RoleType.ELDER,
            PatientMember.patient_id == active_patient, PatientMember.role == RoleType.ELDER,
        ))
    if email is None:
        row.status = "expired"
        await db.commit()
        return DeviceState(status="expired")
    row.status, row.consumed_at = "consumed", now
    user_id = row.created_elder_id
    access, refresh = await issue(db, user_id, request_origin(request))
    return DeviceSession(user_id=user_id, session_id=session_metadata(access)["session_id"], email=email,
                         access_token=access, refresh_token=refresh, role=None, profile_role=RoleType.ELDER,
                         email_verified=False)
