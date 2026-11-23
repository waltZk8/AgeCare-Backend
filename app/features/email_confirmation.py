"""Correo transaccional por HTTPS. Ningún token se devuelve ni se registra."""
import hashlib
import html
import logging
import secrets
from datetime import datetime, timedelta, timezone
import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rate_limit import simple_rate_limit
from app.models.user import User
from app.models.circle import EmailConfirmation

router = APIRouter(prefix="/auth", tags=["email"])
logger = logging.getLogger("agecare.email")

def log_email_configuration(settings, source="request") -> list[str]:
    """Registrar solo los nombres ausentes, nunca valores, claves o direcciones."""
    checks = {
        "EMAIL_ENABLED": bool(settings.email_enabled),
        "BREVO_API_KEY": bool(settings.brevo_api_key.get_secret_value().strip()),
        "EMAIL_FROM": bool(settings.email_from),
        "APP_PUBLIC_URL": str(settings.app_public_url).startswith("https://"),
    }
    missing = [name for name, ready in checks.items() if not ready]
    if missing:
        logger.warning("confirmation_email_not_configured source=%s missing=%s", source, ",".join(missing))
    else:
        logger.info("confirmation_email_configuration_ready source=%s", source)
    return missing

def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()

def is_mobile(request: Request) -> bool:
    return request.headers.get('X-AgeCare-Client') == 'mobile'


def confirmation_email(name: str, token: str, origin: str) -> tuple[str, str]:
    safe_name, safe_token = html.escape(name), html.escape(token)
    if token.isdecimal() and len(token) == 12:
        display = ' '.join(token[index:index + 4] for index in range(0, 12, 4))
        content = f'''<!doctype html><html lang="es"><head><meta charset="utf-8"></head><body style="margin:0;background:#f5f3ed;color:#28324c;font-family:Arial,sans-serif"><table role="presentation" style="width:100%;padding:24px"><tr><td><table role="presentation" style="width:100%;max-width:560px;margin:auto;background:#fffdf8;border:1px solid #d5d9e3;border-radius:20px"><tr><td style="padding:32px"><h1 style="font-size:26px;color:#3545b4">AgeCare</h1><p>Hola, {safe_name}. Confirma tu correo desde la aplicación móvil.</p><p>Entra a Mi cuenta y copia este código:</p><p style="background:#ece7fa;padding:16px;border-radius:12px;font-size:24px;font-family:monospace;letter-spacing:2px">{display}</p><p>Vence en 15 minutos y se usa una sola vez. No compartas el código. Si no creaste esta cuenta, ignora este mensaje.</p></td></tr></table></td></tr></table></body></html>'''
        return content, f'Hola, {name}. Confirma tu correo en AgeCare, Mi cuenta. Código: {display}. Vence en 15 minutos y se usa una sola vez. No lo compartas.'
    legacy_url = origin.rstrip('/') + '/conectado/#confirmar=' + token
    safe_url = html.escape(legacy_url, quote=True)
    content = f'''<!doctype html><html lang="es"><head><meta charset="utf-8"></head><body style="margin:0;background:#f5f3ed;color:#28324c;font-family:Arial,sans-serif"><table role="presentation" style="width:100%;padding:24px"><tr><td><table role="presentation" style="width:100%;max-width:560px;margin:auto;background:#fffdf8;border:1px solid #d5d9e3;border-radius:20px"><tr><td style="padding:32px"><h1 style="font-size:26px;color:#3545b4">AgeCare</h1><p>Hola, {safe_name}. Gracias por crear tu cuenta.</p><p>Abre AgeCare en tu teléfono, entra a Mi cuenta y pega este código en Confirmar correo:</p><p style="background:#ece7fa;padding:16px;border-radius:12px;overflow-wrap:anywhere;font-family:monospace">{safe_token}</p><p>Si todavía usas la versión web, <a href="{safe_url}">confirma tu correo aquí</a>.</p><p>El código vence en 24 horas y se usa una sola vez. Si no creaste esta cuenta, ignora este mensaje.</p></td></tr></table></td></tr></table></body></html>'''
    return content, f"Hola, {name}. Abre AgeCare en tu teléfono, entra a Mi cuenta y pega este código en Confirmar correo: {token}\nSi todavía usas la versión web, confirma aquí: {legacy_url}\nVence en 24 horas. Si no creaste la cuenta, ignora este mensaje."

async def post_transactional_email(settings, message):
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
        return await client.post("https://api.brevo.com/v3/smtp/email", headers={
            "api-key": settings.brevo_api_key.get_secret_value(),
        }, json={"sender": {"name": "AgeCare", "email": str(settings.email_from)}, **message})


async def send_confirmation_message(user: User, url: str) -> bool:
    settings = get_settings()
    content, plain = confirmation_email(user.full_name, url, str(settings.app_public_url))
    try:
        response = await post_transactional_email(settings, {
            "to": [{"email": user.email, "name": user.full_name}],
            "subject": "Bienvenido a AgeCare: confirma tu correo",
            "htmlContent": content, "textContent": plain,
        })
        if response.status_code == 201:
            return True
        logger.warning("confirmation_delivery_rejected status=%s", response.status_code)
    except httpx.HTTPError:
        logger.warning("confirmation_delivery_transport_error")
    return False

async def issue_confirmation(db: AsyncSession, user: User, mobile: bool = False) -> str:
    settings = get_settings()
    if getattr(user, "email_verified", False):
        return "verified"
    if log_email_configuration(settings):
        return "not_configured"
    now = datetime.now(timezone.utc)
    # Serializar reenvíos por cuenta y limitar también por usuario, no solo IP.
    user = await db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    if user.email_verified:
        await db.commit()
        return "verified"
    recent = await db.scalar(select(EmailConfirmation).where(EmailConfirmation.user_id == user.id, EmailConfirmation.created_at > now - timedelta(minutes=1)).limit(1))
    if recent:
        return "cooldown"
    token = f'{secrets.randbelow(10**12):012d}' if mobile else secrets.token_urlsafe(32)
    await db.execute(delete(EmailConfirmation).where(EmailConfirmation.user_id == user.id))
    db.add(EmailConfirmation(user_id=user.id, token_hash=token_digest(token), expires_at=now + (timedelta(minutes=15) if mobile else timedelta(hours=24))))
    await db.commit()
    return "sent" if await send_confirmation_message(user, token) else "failed"

class ConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=128)

@router.post("/confirmation-email", dependencies=[Depends(simple_rate_limit(max_requests=3, window_seconds=60))])
async def resend(request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    return {"confirmation_status": await issue_confirmation(db, user, mobile=is_mobile(request))}


class NumericConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r'^[0-9]{12}$')


@router.post('/verify-email-code', dependencies=[Depends(simple_rate_limit(max_requests=10, window_seconds=60))])
async def verify_mobile_code(payload: NumericConfirmationRequest, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    now = datetime.now(timezone.utc)
    user = await db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    record = await db.scalar(select(EmailConfirmation).where(
        EmailConfirmation.user_id == user.id,
        EmailConfirmation.token_hash == token_digest(payload.token),
        EmailConfirmation.expires_at > now,
    ).with_for_update().execution_options(populate_existing=True))
    if record is None or (record.used_at is not None and not user.email_verified):
        raise AppError(400, 'INVALID_CONFIRMATION', 'El código no es válido o ya venció. Solicita otro desde Mi cuenta.')
    if record.used_at is not None:
        return {'email_verified': True, 'user_id': user.id, 'already_verified': True}
    user.email_verified = True
    record.used_at = now
    await db.commit()
    return {'email_verified': True, 'user_id': user.id, 'already_verified': False}

@router.post("/verify-email", dependencies=[Depends(simple_rate_limit(max_requests=10, window_seconds=60))])
async def verify(payload: ConfirmationRequest, db: AsyncSession = Depends(get_db)):
    now = datetime.now(timezone.utc)
    criteria=(EmailConfirmation.token_hash == token_digest(payload.token), EmailConfirmation.expires_at > now)
    record = await db.scalar(select(EmailConfirmation).where(*criteria))
    if record is None:
        raise AppError(400, "INVALID_CONFIRMATION", "El enlace no es válido o ya venció. Inicia sesión y solicita otro correo.")
    # Orden de bloqueo consistente con el reenvío: usuario, luego token.
    user = await db.scalar(select(User).where(User.id == record.user_id).with_for_update())
    if user is None:
        raise AppError(400, "INVALID_CONFIRMATION", "El enlace no es válido.")
    record = await db.scalar(select(EmailConfirmation).where(*criteria).with_for_update().execution_options(populate_existing=True))
    if record is None:
        raise AppError(400, "INVALID_CONFIRMATION", "El enlace no es válido o ya fue utilizado.")
    if record.used_at is not None:
        if not user.email_verified:
            raise AppError(400, "INVALID_CONFIRMATION", "El enlace ya fue utilizado. Inicia sesión y revisa el estado de tu correo.")
        # Repetir la confirmación no autentica, no renueva sesiones ni cambia cuentas.
        return {"email_verified": True, "user_id": user.id, "already_verified": True}
    user.email_verified = True
    record.used_at = now
    await db.commit()
    return {"email_verified": True,"user_id":user.id,"already_verified":False}
