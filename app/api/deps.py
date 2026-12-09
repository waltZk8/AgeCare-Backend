"""
Dependencias compartidas entre routers.

`get_current_user` es la dependencia que reemplaza, para endpoints
autenticados, al `Authorization: Bearer <access_token>` que exige la sección
2.2 de la Especificación de Endpoints Backend v1. Es la que usa
`POST /api/v1/patients` para saber quién está creando el paciente y
registrarlo como owner en `patient_members`.
"""
from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import session_superseded, unauthorized
from app.core.security import TokenPayloadError, TokenType, decode_token
from app.core.security import decode_payload
from app.models.product import RefreshSession
from datetime import datetime, timezone
from app.models.user import User

# auto_error=False: si falta el header devolvemos NUESTRO formato de error
# (unauthorized()) en vez de que Starlette/FastAPI arme uno propio distinto
# al estándar de la sección 2.4.
_bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """
    Resuelve el usuario autenticado a partir del access_token.

    Lanza `AppError` 401 UNAUTHORIZED (formato estándar) si el header falta,
    el token es inválido/expiró, o el usuario ya no existe.
    """
    if credentials is None or not credentials.credentials:
        raise unauthorized("Debes iniciar sesión para realizar esta acción.")

    try:
        claims = decode_payload(credentials.credentials, expected_type=TokenType.ACCESS)
        user_id: UUID = UUID(claims['sub'])
    except TokenPayloadError:
        raise unauthorized() from None

    user = await db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise unauthorized() from None

    if not claims.get('sid') and getattr(user, "password_was_reset", False):
        raise unauthorized('La sesión se cerró. Inicia sesión nuevamente.')
    if claims.get('sid'):
        active = await db.scalar(select(RefreshSession.id).where(RefreshSession.family_id==UUID(claims['sid']), RefreshSession.user_id==user_id, RefreshSession.revoked_at.is_(None), RefreshSession.used_at.is_(None), RefreshSession.expires_at > datetime.now(timezone.utc)).limit(1))
        if active is None:
            superseded = await db.scalar(select(RefreshSession.id).where(
                RefreshSession.family_id == UUID(claims['sid']),
                RefreshSession.user_id == user_id, RefreshSession.superseded.is_(True),
            ).limit(1))
            if superseded is not None:
                raise session_superseded()
            raise unauthorized('La sesión se cerró. Inicia sesión nuevamente.')

    return user
