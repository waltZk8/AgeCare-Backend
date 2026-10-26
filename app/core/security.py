"""
Utilidades de seguridad.

- Hash de contraseñas con Argon2 (ganador del Password Hashing Competition;
  es la opción recomendada en la Documentación de Seguridad junto a bcrypt).
- Emisión y validación de JSON Web Tokens firmados con HS256, siguiendo la
  sección 2.2 de la Especificación de Endpoints Backend v1:
    * access_token  -> vigencia 30 min, incluye user_id.
    * refresh_token -> vigencia 30 días.

Las sesiones nuevas vinculan los JWT a `refresh_sessions`: rotación de uso único,
revocación por familia y cierre de sesión en el servidor. El navegador recibe
el refresh mediante cookie HttpOnly; el token de acceso permanece en memoria.
"""
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from uuid import UUID, uuid4

import jwt
from passlib.context import CryptContext

from app.core.config import get_settings

settings = get_settings()

# schemes=["argon2"]: un solo esquema activo. deprecated="auto" permite migrar
# de esquema en el futuro (ej. si se decidiera sumar bcrypt) sin romper hashes
# ya emitidos.
_pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")


class TokenType(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"


def hash_password(plain_password: str) -> str:
    """Genera el hash Argon2 de una contraseña en texto plano."""
    return _pwd_context.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verifica una contraseña en texto plano contra su hash almacenado."""
    return _pwd_context.verify(plain_password, password_hash)


def _create_token(user_id: UUID, token_type: TokenType, expires_delta: timedelta, *, session_id: UUID | None = None, token_id: UUID | None = None) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "type": token_type.value,
        "iat": now,
        "exp": now + expires_delta,
        'jti': str(token_id or uuid4()),
    }
    if session_id is not None:
        payload['sid'] = str(session_id)
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_access_token(user_id: UUID, session_id: UUID | None = None) -> str:
    return _create_token(
        user_id, TokenType.ACCESS, timedelta(minutes=settings.access_token_expire_minutes), session_id=session_id
    )


def create_refresh_token(user_id: UUID, session_id: UUID | None = None, token_id: UUID | None = None, expires_at: datetime | None = None) -> str:
    return _create_token(
        user_id, TokenType.REFRESH, (expires_at-datetime.now(timezone.utc)) if expires_at else timedelta(days=settings.refresh_token_expire_days), session_id=session_id, token_id=token_id
    )


class TokenPayloadError(Exception):
    """El token es inválido, expiró o no corresponde al tipo esperado."""


def decode_payload(token: str, expected_type: TokenType, *, allow_expired: bool = False) -> dict:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm], options={'require':['sub','exp','iat','type'],'verify_exp':not allow_expired})
        if payload.get('type') != expected_type.value:
            raise TokenPayloadError('Tipo de token inesperado')
        UUID(payload['sub'])
        if 'sid' in payload:
            UUID(payload['sid'])
        return payload
    except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
        raise TokenPayloadError('Token inválido') from exc


def decode_token(token: str, expected_type: TokenType) -> UUID:
    """
    Decodifica y valida un JWT. Devuelve el user_id (UUID) contenido en `sub`.
    Lanza TokenPayloadError ante cualquier problema (firma, expiración, tipo).
    El llamador (dependencia de FastAPI) traduce esto al error HTTP 401
    estándar de la API.
    """
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError as exc:
        raise TokenPayloadError(str(exc)) from exc

    if payload.get("type") != expected_type.value:
        raise TokenPayloadError("Tipo de token inesperado")

    try:
        return UUID(payload["sub"])
    except (KeyError, ValueError) as exc:
        raise TokenPayloadError("Payload de token inválido") from exc
