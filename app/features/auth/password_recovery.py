"""Restablecimiento por correo. El selector permite contar errores sin recibir un email."""
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, Response
from pydantic import BaseModel, EmailStr, Field, TypeAdapter, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload

from app.core.config import get_settings
from app.core.database import AsyncSessionLocal, get_db
from app.core.exceptions import AppError
from app.core.rate_limit import check_rate_limit, simple_rate_limit
from app.core.security import hash_password
from app.features.auth.schemas import AccountPassword
from app.features.email_confirmation import post_transactional_email
from app.models.password_reset import PasswordResetCode
from app.models.product import PushSubscription, RefreshSession
from app.models.mobile_notices import DeviceToken, ReminderSyncCredential
from app.models.user import User

router = APIRouter(prefix="/password")
logger = logging.getLogger("agecare.password_recovery")
EMAIL = TypeAdapter(EmailStr)
MAX_ATTEMPTS = 5
DAILY_LIMIT = 5
SELECTOR_LENGTH = 16  # token_urlsafe(12) has exactly 16 characters.


class RecoveryRequest(BaseModel):
    email: str = Field(min_length=1, max_length=255)


class ResetRequest(BaseModel):
    reset_token: str
    new_password: AccountPassword


def digest(purpose: str, value: str) -> str:
    key = get_settings().jwt_secret.encode()
    return hmac.digest(key, f"password-reset:{purpose}:{value}".encode(), "sha256").hex()


def eligible(user: User | None) -> bool:
    return bool(user and user.account_kind == "standard" and user.email_verified
                and not user.email.casefold().endswith("@assisted.agecare.invalid"))


async def issue_code(email: str):
    async with AsyncSessionLocal() as db:
        user = await db.scalar(select(User).options(raiseload("*")).where(func.lower(User.email) == email).with_for_update())
        if not eligible(user):
            return None
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=1)
        rows = PasswordResetCode.user_id == user.id
        await db.execute(delete(PasswordResetCode).where(rows, PasswordResetCode.created_at <= cutoff))
        count = await db.scalar(select(func.count()).select_from(PasswordResetCode).where(rows))
        if count >= DAILY_LIMIT:
            return None
        await db.execute(update(PasswordResetCode).where(rows, PasswordResetCode.used_at.is_(None)).values(used_at=now))
        selector = secrets.token_urlsafe(12)
        token = selector + secrets.token_urlsafe(24)
        recipient = user.email
        db.add(PasswordResetCode(user_id=user.id, selector_hash=digest("selector", selector),
                                 code_hash=digest(recipient, token), created_at=now,
                                 expires_at=now + timedelta(minutes=15)))
        await db.commit()
        return recipient, token


async def deliver_recovery(email: str):
    try:
        settings = get_settings()
        if not (settings.email_enabled and settings.email_from and settings.brevo_api_key.get_secret_value().strip()):
            logger.warning("password_recovery_delivery_unavailable")
            return
        issued = await issue_code(email)
        if issued is None:
            return
        recipient, token = issued
        response = await post_transactional_email(settings, {
            "to": [{"email": recipient}],
            "subject": "Recupera tu contraseña de AgeCare",
            "textContent": (
                f"Para cambiar tu contraseña, copia este código completo en AgeCare:\n\n{token}\n\n"
                "El código vence en 15 minutos y solo se puede usar una vez. "
                "No lo compartas. Si no fuiste tú, ignora este mensaje."
            ),
        })
        if response.status_code != 201:
            logger.warning("password_recovery_delivery_unavailable")
    except Exception:
        # El proveedor o la base pueden incluir datos personales en sus excepciones.
        logger.warning("password_recovery_delivery_unavailable")


@router.post("/recovery", status_code=204, dependencies=[Depends(simple_rate_limit(10, 60))])
async def recovery(payload: RecoveryRequest, tasks: BackgroundTasks):
    try:
        email = EMAIL.validate_python(payload.email.strip()).casefold()
    except ValidationError:
        # Incluye los identificadores sintéticos de cuentas asistidas.
        return Response(status_code=204)
    try:
        check_rate_limit(("password-recovery-email", digest("email", email)), 3, 600)
    except AppError:
        return Response(status_code=204)
    tasks.add_task(deliver_recovery, email)
    return Response(status_code=204)


def invalid_code():
    return AppError(400, "INVALID_RESET_CODE", "El código no es válido o ya venció. Solicita otro.")


@router.post("/reset", status_code=204, dependencies=[Depends(simple_rate_limit(20, 60))])
async def reset(payload: ResetRequest, db: AsyncSession = Depends(get_db)):
    token = payload.reset_token
    if len(token) > 128 or not token.isascii():
        raise invalid_code()
    selector_hash = digest("selector", token[:SELECTOR_LENGTH])
    user = await db.scalar(select(User).options(raiseload("*")).where(User.id == select(PasswordResetCode.user_id).where(
        PasswordResetCode.selector_hash == selector_hash).scalar_subquery()).with_for_update())
    if not eligible(user):
        raise invalid_code()
    now = datetime.now(timezone.utc)
    record = await db.scalar(select(PasswordResetCode).where(
        PasswordResetCode.selector_hash == selector_hash, PasswordResetCode.user_id == user.id,
        PasswordResetCode.used_at.is_(None), PasswordResetCode.expires_at > now,
        PasswordResetCode.attempts < MAX_ATTEMPTS,
    ).with_for_update())
    if record is None:
        raise invalid_code()
    if not hmac.compare_digest(record.code_hash, digest(user.email, token)):
        record.attempts += 1
        await db.commit()
        raise invalid_code()

    user.password_hash = hash_password(payload.new_password)
    user.password_was_reset = True
    record.used_at = now
    await db.execute(update(RefreshSession).where(RefreshSession.user_id == user.id,
                     RefreshSession.revoked_at.is_(None)).values(revoked_at=now))
    await db.execute(delete(PushSubscription).where(PushSubscription.user_id == user.id))
    await db.execute(delete(DeviceToken).where(DeviceToken.user_id == user.id))
    await db.execute(delete(ReminderSyncCredential).where(ReminderSyncCredential.user_id == user.id))
    await db.commit()
    return Response(status_code=204)
