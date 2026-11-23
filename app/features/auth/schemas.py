"""
Schemas de entrada/salida del feature `auth`.

Los nombres de campo replican exactamente lo que envía/espera
`lib/features/auth/data/auth_repository.dart` y lo que documenta la sección
3.1 de la Especificación de Endpoints Backend v1.
"""
import re
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, EmailStr, Field, TypeAdapter, field_validator

from app.models.enums import RoleType

_ASSISTED_EMAIL = re.compile(r"elder-[0-9a-f]{32}@assisted\.agecare\.invalid", re.IGNORECASE | re.ASCII)
_STANDARD_EMAIL = TypeAdapter(EmailStr)


def _strong_password(value: str) -> str:
    if not re.search(r"[a-zA-Z]", value) or not re.search(r"[0-9]", value):
        raise ValueError("Debe incluir al menos una letra y un número")
    return value


AccountPassword = Annotated[str, Field(min_length=8, max_length=128), AfterValidator(_strong_password)]


class RegisterRequest(BaseModel):
    """Body de POST /api/v1/auth/register."""

    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    profile_role: RoleType = RoleType.FAMILY
    # La regla (mínimo 8, al menos una letra y un número) es la misma que ya
    # valida register_screen.dart en el cliente; se repite aquí porque el
    # backend NUNCA debe confiar en la validación del cliente.
    password: AccountPassword
    phone: str | None = Field(default=None, max_length=32)
    # Aceptado por compatibilidad de contrato con la app, pero el flujo de
    # invitaciones es explícitamente parte de un hito posterior (módulo de
    # Pacientes/Onboarding completo, sección 4.5-4.6 de la especificación).
    # Si llega, el endpoint responde 400 FEATURE_NOT_AVAILABLE en vez de
    # ignorarlo silenciosamente (ver app/features/auth/router.py).
    invitation_token: str | None = None
    locale: str = Field(default="es", max_length=8)

    @field_validator('email')
    @classmethod
    def normalized_email(cls,value):
        return str(value).casefold()

    @field_validator("full_name")
    @classmethod
    def full_name_not_blank(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 2:
            raise ValueError("Escribe tu nombre completo")
        return v


class RegisterResponse(BaseModel):
    """
    Respuesta 201 de POST /api/v1/auth/register.

    `role` viaja siempre en `null` en este MVP porque el flujo de invitación
    (único caso en que el registro trae un rol asignado) no está implementado
    todavía. `auth_repository.dart` ya maneja ese caso: si `role` es null,
    usa la sesión recién creada tal cual, sin llamar a GET /users/me.
    """

    user_id: UUID
    session_id: UUID | None = None
    email: EmailStr
    role: RoleType | None = None
    access_token: str
    refresh_token: str
    profile_role: RoleType = RoleType.FAMILY
    email_verified: bool = False
    confirmation_status: str = "not_configured"


class LoginRequest(BaseModel):
    """Credenciales de POST /api/v1/auth/login."""

    email: str
    password: str = Field(min_length=1,max_length=128)

    @field_validator('email', mode='before')
    @classmethod
    def normalized_email(cls,value):
        # Pass synthetic identifiers to login so they receive the same 401 as
        # an unknown account. Email sending and registration still use EmailStr.
        if isinstance(value, str) and _ASSISTED_EMAIL.fullmatch(value.strip()):
            return value.strip().casefold()
        return _STANDARD_EMAIL.validate_python(value).casefold()


class LoginResponse(RegisterResponse):
    """Mismo contrato de sesión que el registro; role sigue siendo contextual."""
