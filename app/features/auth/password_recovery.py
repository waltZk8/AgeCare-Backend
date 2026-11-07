"""Recovery per security v1 §2.1 and endpoints v1 §3.5–3.6.

Fixed provider, no return URL supplied by callers, generic acceptance,
15-minute one-use hash, per-account cooldown, atomic session revocation.
"""
import html
import logging
import secrets
from datetime import datetime, timedelta, timezone
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import select, update, delete, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rate_limit import simple_rate_limit
from app.core.security import hash_password
from app.features.auth.schemas import RegisterRequest
from app.features.email_confirmation import token_digest
from app.models.password_reset import PasswordReset
from app.models.product import RefreshSession, PushSubscription
from app.models.user import User

router = APIRouter(prefix='/auth/password', tags=['auth'])
logger = logging.getLogger('agecare.recovery')


def require_origin(request):
    settings = get_settings()
    allowed = {str(settings.app_public_url).rstrip('/'), *[s.rstrip('/') for s in settings.cors_origins]}
    origin = request.headers.get('origin')
    if (origin and origin.rstrip('/') not in allowed) or (not origin and request.headers.get('sec-fetch-site') == 'cross-site'):
        raise AppError(403, 'INVALID_ORIGIN', 'Abre AgeCare desde su aplicación o sitio autorizado.')


class RecoveryInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: EmailStr = Field(max_length=255)


class ResetInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reset_token: str = Field(min_length=32, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    new_password: str = Field(min_length=8, max_length=128, repr=False)

    @field_validator('new_password')
    @classmethod
    def strong(cls, value):
        return RegisterRequest.password_must_be_strong(value)


async def deliver_recovery(email: str, token: str):
    """Contains no health/account profile information and never logs token/email."""
    settings = get_settings()
    safe = html.escape(token)
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            result = await client.post('https://api.brevo.com/v3/smtp/email',
                headers={'api-key': settings.brevo_api_key.get_secret_value()}, json={
                    'sender': {'name': 'AgeCare', 'email': str(settings.email_from)},
                    'to': [{'email': email}], 'subject': 'AgeCare: restablece tu contraseña',
                    'textContent': f'Abre AgeCare y elige Recuperar contraseña. Copia este código completo: {token}\nVence en 15 minutos y solo puede usarse una vez. Al cambiar la contraseña se cerrarán todas tus sesiones. Si no lo pediste, ignora este mensaje.',
                    'htmlContent': f'<html lang="es"><body><h1>Restablece tu contraseña</h1><p>Abre AgeCare, elige Recuperar contraseña y copia este código completo:</p><p style="overflow-wrap:anywhere"><strong>{safe}</strong></p><p>Vence en 15 minutos y solo puede usarse una vez. Al cambiar tu contraseña se cerrarán todas tus sesiones. Si no lo pediste, ignora este mensaje.</p></body></html>',
                })
        if result.status_code != 201:
            logger.warning('recovery_delivery_rejected status=%s', result.status_code)
    except httpx.HTTPError:
        logger.warning('recovery_delivery_unavailable')


@router.post('/recovery', status_code=202, response_class=Response, dependencies=[Depends(simple_rate_limit(max_requests=5, window_seconds=60))])
async def recover(payload: RecoveryInput, request: Request, response: Response, background: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    require_origin(request)
    response.headers['Cache-Control'] = 'no-store'
    settings = get_settings()
    if not settings.email_enabled or not settings.brevo_api_key.get_secret_value() or not settings.email_from:
        return Response(status_code=202, headers={'Cache-Control': 'no-store'})
    user = await db.scalar(select(User).where(func.lower(User.email) == str(payload.email).casefold()).with_for_update())
    if user is not None:
        now = datetime.now(timezone.utc)
        recent = list(await db.scalars(select(PasswordReset.created_at).where(PasswordReset.user_id == user.id, PasswordReset.created_at > now - timedelta(hours=1))))
        if len(recent) < 5 and not any((d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d) > now - timedelta(minutes=1) for d in recent):
            token = secrets.token_urlsafe(32)
            # Keep records for rate controls and legacy-session revocation.
            await db.execute(update(PasswordReset).where(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None)).values(expires_at=now))
            db.add(PasswordReset(user_id=user.id, token_hash=token_digest(token), created_at=now, expires_at=now + timedelta(minutes=15)))
            await db.commit()
            background.add_task(deliver_recovery, user.email, token)
    return Response(status_code=202, headers={'Cache-Control': 'no-store'})


@router.post('/reset', status_code=204, response_class=Response, dependencies=[Depends(simple_rate_limit(max_requests=10, window_seconds=60))])
async def reset(payload: ResetInput, request: Request, db: AsyncSession = Depends(get_db)):
    require_origin(request)
    now = datetime.now(timezone.utc)
    criteria = (PasswordReset.token_hash == token_digest(payload.reset_token), PasswordReset.used_at.is_(None), PasswordReset.expires_at > now)
    record = await db.scalar(select(PasswordReset).where(*criteria))
    invalid = lambda: AppError(400, 'INVALID_RESET_TOKEN', 'El código no es válido, ya fue utilizado o venció. Solicita uno nuevo.')
    if record is None:
        raise invalid()
    # Match lock order used by issue/refresh/logout; recheck after acquiring.
    user = await db.scalar(select(User).where(User.id == record.user_id).with_for_update())
    record = await db.scalar(select(PasswordReset).where(*criteria, PasswordReset.expires_at > datetime.now(timezone.utc)).with_for_update().execution_options(populate_existing=True))
    if user is None or record is None:
        raise invalid()
    user.password_hash = hash_password(payload.new_password)
    record.used_at = now
    await db.execute(update(PasswordReset).where(PasswordReset.user_id == user.id, PasswordReset.id != record.id, PasswordReset.used_at.is_(None)).values(expires_at=now))
    await db.execute(update(RefreshSession).where(RefreshSession.user_id == user.id).values(revoked_at=now))
    await db.execute(delete(PushSubscription).where(PushSubscription.user_id == user.id))
    await db.commit()
    return Response(status_code=204, headers={'Cache-Control': 'no-store'})
