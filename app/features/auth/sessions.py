"""Refresh de uso único con revocación de familia ante reutilización."""
import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
from urllib.parse import urlsplit
from fastapi import Request, Response
from sqlalchemy import select, update, delete
from app.core.config import get_settings
from app.core.exceptions import AppError, unauthorized
from app.core.security import create_access_token, create_refresh_token, decode_payload, TokenType, TokenPayloadError
from app.models.product import RefreshSession, PushSubscription
from app.models.user import User

COOKIE = 'agecare_refresh'


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def request_origin(request):
    value = request.headers.get('origin')
    if not value:
        return None
    parsed = urlsplit(value)
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('','/') or len(value)>255:
        raise AppError(403, 'INVALID_ORIGIN', 'Origen de sesión inválido.')
    local = parsed.scheme == 'http' and parsed.hostname in ('localhost','127.0.0.1','testserver')
    if parsed.scheme != 'https' and not local:
        raise AppError(403, 'INVALID_ORIGIN', 'La sesión requiere HTTPS.')
    return value.rstrip('/')


def set_cookie(response: Response, token: str):
    settings = get_settings()
    expires = decode_payload(token, TokenType.REFRESH)['exp']
    seconds = max(0, int(expires - datetime.now(timezone.utc).timestamp()))
    response.set_cookie(COOKIE, token, max_age=seconds,
        httponly=True, secure=settings.environment not in ('development','test'), samesite='strict',
        path=settings.api_v1_prefix+'/auth')


def clear_cookie(response):
    response.delete_cookie(COOKIE, path=get_settings().api_v1_prefix+'/auth', httponly=True, samesite='strict', secure=get_settings().environment not in ('development','test'))


async def issue(db, user_id, origin=None, family_id=None, expires_at=None):
    now = datetime.now(timezone.utc)
    family_id = family_id or uuid4()
    token_id = uuid4()
    expires = expires_at or now + timedelta(days=get_settings().refresh_token_expire_days)
    token = create_refresh_token(user_id, family_id, token_id, expires)
    db.add(RefreshSession(id=token_id, family_id=family_id, user_id=user_id, token_hash=hashlib.sha256(token.encode()).hexdigest(), origin=origin, expires_at=expires))
    await db.commit()
    return create_access_token(user_id, family_id), token


async def refresh(db, token, request, explicit=False):
    try:
        payload = decode_payload(token, TokenType.REFRESH)
        token_id = UUID(payload['jti'])
        family = UUID(payload['sid'])
    except (TokenPayloadError, KeyError, ValueError):
        raise unauthorized('Vuelve a iniciar sesión para renovar tu acceso.') from None
    await db.scalar(select(User.id).where(User.id==UUID(payload['sub'])).with_for_update())
    row = await db.scalar(select(RefreshSession).where(RefreshSession.id==token_id).with_for_update().execution_options(populate_existing=True))
    now = datetime.now(timezone.utc)
    if row is None or row.family_id != family or not hmac.compare_digest(row.token_hash, hashlib.sha256(token.encode()).hexdigest()) or row.user_id != UUID(payload['sub']):
        raise unauthorized()
    if not explicit:
        origin = request_origin(request)
        if request.headers.get('sec-fetch-site') == 'cross-site' or (origin and origin != row.origin):
            raise AppError(403, 'SESSION_ORIGIN_MISMATCH', 'Renueva la sesión desde el mismo sitio donde iniciaste sesión.')
    if row.used_at is not None:
        await db.execute(delete(PushSubscription).where(PushSubscription.family_id==family))
        await db.execute(update(RefreshSession).where(RefreshSession.family_id==family).values(revoked_at=now))
        await db.commit()
        raise unauthorized('La sesión se invalidó por reutilización. Inicia sesión nuevamente.')
    if row.revoked_at is not None or utc(row.expires_at) <= now:
        raise unauthorized()
    user = await db.get(User, row.user_id)
    if user is None:
        raise unauthorized()
    row.used_at = now
    return await issue(db, row.user_id, row.origin, row.family_id, utc(row.expires_at))


async def revoke(db, token, request, explicit=False):
    if not token:
        return
    try:
        payload = decode_payload(token, TokenType.REFRESH)
        await db.scalar(select(User.id).where(User.id==UUID(payload['sub'])).with_for_update())
        row = await db.get(RefreshSession, UUID(payload['jti']))
    except (TokenPayloadError, ValueError, KeyError):
        return
    if row is None or not hmac.compare_digest(row.token_hash, hashlib.sha256(token.encode()).hexdigest()):
        return
    if not explicit:
        origin = request_origin(request)
        if request.headers.get('sec-fetch-site')=='cross-site' or (origin and origin != row.origin):
            raise AppError(403, 'SESSION_ORIGIN_MISMATCH', 'Cierra la sesión desde el mismo sitio.')
    await db.execute(update(RefreshSession).where(RefreshSession.family_id==row.family_id).values(revoked_at=datetime.now(timezone.utc)))
    await db.execute(delete(PushSubscription).where(PushSubscription.family_id==row.family_id))
    await db.commit()
