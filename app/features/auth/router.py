"""
Router del feature `auth`.

Corresponde a `lib/features/auth/` del frontend: implementa registro y login.

Refresh, logout y recuperación de contraseña permanecen pendientes.
"""
import logging
from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rate_limit import simple_rate_limit
from app.features.auth.schemas import LoginRequest, LoginResponse, RegisterRequest, RegisterResponse
from app.features.auth.service import login_user, register_user
from app.features.email_confirmation import issue_confirmation
from app.models.enums import RoleType

router = APIRouter(prefix="/auth", tags=["auth"])

@router.get("/options")
async def registration_options():
    """Contrato público para evitar registrar perfiles contra una API anterior."""
    return {"profiles":[role.value for role in RoleType],"invitation_required":["caregiver","doctor","elder"]}


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="Iniciar sesión con una cuenta registrada",
    dependencies=[Depends(simple_rate_limit(max_requests=5, window_seconds=60))],
)
async def login(
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    user, access_token, refresh_token = await login_user(db, payload)
    return LoginResponse(
        user_id=user.id,
        email=user.email,
        role=None,
        access_token=access_token,
        refresh_token=refresh_token,
        profile_role=getattr(user, "profile_role", RoleType.FAMILY),
        email_verified=getattr(user, "email_verified", False),
    )


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar cuenta y perfil declarado",
    # Dependencia de rate limiting ilustrativa: máx. 5 intentos de registro
    # por IP cada 60 segundos (ver docstring de simple_rate_limit sobre por
    # qué esto es solo un punto de partida, no una solución de producción).
    dependencies=[Depends(simple_rate_limit(max_requests=5, window_seconds=60))],
)
async def register(
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> RegisterResponse:
    """
    Crea una cuenta con el perfil seleccionado. El acceso a cada paciente
    se asigna mediante membresía; elegir un perfil no concede ese acceso.
    """
    user, access_token, refresh_token = await register_user(db, payload)
    response = RegisterResponse(
        user_id=user.id,
        email=user.email,
        role=None,  # ver docstring de RegisterResponse
        access_token=access_token,
        refresh_token=refresh_token,
        profile_role=user.profile_role,
        email_verified=user.email_verified,
    )
    try:
        response.confirmation_status = await issue_confirmation(db, user)
    except Exception:
        # La cuenta ya quedó creada: no inducir reintentos de registro.
        await db.rollback()
        logging.getLogger("agecare.email").warning("confirmation_issue_failed")
        response.confirmation_status = "failed"
    return response
