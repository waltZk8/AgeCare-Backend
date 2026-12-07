"""
Router del feature `auth`.

Corresponde a `lib/features/auth/` del frontend: implementa registro y login.

Incluye refresh rotatorio y logout revocable. Recuperación de contraseña mediante correo verificado.
"""
import logging
from hashlib import sha256
from uuid import UUID
from types import SimpleNamespace
from fastapi import APIRouter, Depends, status, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.rate_limit import check_rate_limit, simple_rate_limit
from app.features.auth.schemas import LoginRequest, LoginResponse, RegisterRequest, RegisterResponse
from app.features.auth.service import login_user, register_user
from app.features.email_confirmation import issue_confirmation
from app.models.enums import RoleType
from app.features.auth.sessions import request_origin, set_cookie, clear_cookie, refresh as rotate_session, revoke, COOKIE
from app.features.auth.sessions import session_metadata, supersede_previous, inspect_session, revoke_access, cookie_family, require_context
from app.core.exceptions import AppError, unauthorized
from app.models.user import User

from app.features.auth.password_recovery import router as password_router

router = APIRouter(prefix="/auth", tags=["auth"])
router.include_router(password_router)


async def require_standard_email_account(user: User = Depends(get_current_user)) -> None:
    if getattr(user, "account_kind", "standard") == "assisted":
        raise AppError(403, "ASSISTED_EMAIL_UNAVAILABLE", "Esta cuenta se vincula mediante un código de AgeCare.")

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
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    # El límite por IP se puede esquivar cambiando de dirección; este es por cuenta.
    account = sha256(str(payload.email).strip().lower().encode()).hexdigest()
    check_rate_limit(("login-account", account), 10, 600)
    user, access_token, refresh_token = await login_user(db, payload, request_origin(request))
    await supersede_previous(db,request)
    set_cookie(response, refresh_token)
    return LoginResponse(
        user_id=user.id,
        session_id=session_metadata(access_token)['session_id'],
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
    request: Request,
    http_response: Response,
    db: AsyncSession = Depends(get_db),
) -> RegisterResponse:
    """
    Crea una cuenta con el perfil seleccionado. El acceso a cada paciente
    se asigna mediante membresía; elegir un perfil no concede ese acceso.
    """
    user, access_token, refresh_token = await register_user(db, payload, request_origin(request))
    await supersede_previous(db,request)
    set_cookie(http_response, refresh_token)
    response = RegisterResponse(
        user_id=user.id,
        session_id=session_metadata(access_token)['session_id'],
        email=user.email,
        role=None,  # ver docstring de RegisterResponse
        access_token=access_token,
        refresh_token=refresh_token,
        profile_role=user.profile_role,
        email_verified=user.email_verified,
    )
    try:
        response.confirmation_status = await issue_confirmation(db, user, mobile=request.headers.get('X-AgeCare-Client') == 'mobile')
    except Exception:
        # La cuenta ya quedó creada: no inducir reintentos de registro.
        await db.rollback()
        logging.getLogger("agecare.email").warning("confirmation_issue_failed")
        response.confirmation_status = "failed"
    return response


class SessionToken(BaseModel):
    model_config = ConfigDict(extra='forbid')
    refresh_token: str | None = Field(default=None, min_length=1, max_length=2048)
    expected_user_id: UUID | None = None
    expected_session_id: UUID | None = None


@router.get('/session')
async def current_session(request:Request,response:Response,db:AsyncSession=Depends(get_db)):
    response.headers['Cache-Control']='private, no-store'
    return await inspect_session(db,request.cookies.get(COOKIE),request)


@router.post('/refresh', dependencies=[Depends(simple_rate_limit(max_requests=30, window_seconds=60))])
async def refresh_endpoint(request: Request, response: Response, payload: SessionToken | None = None, db: AsyncSession=Depends(get_db)):
    explicit = bool(payload and payload.refresh_token)
    token = payload.refresh_token if explicit else request.cookies.get(COOKIE)
    if not token:
        raise unauthorized('Inicia sesión para continuar.')
    access, refresh_token = await rotate_session(db,token,request,explicit,payload.expected_user_id if payload else None,payload.expected_session_id if payload else None)
    set_cookie(response, refresh_token)
    response.headers['Cache-Control'] = 'private, no-store'
    return {'access_token':access, 'refresh_token':refresh_token,**session_metadata(access)}


@router.post('/logout', status_code=204)
async def logout_endpoint(request: Request, response: Response, payload: SessionToken | None = None, db: AsyncSession=Depends(get_db)):
    bearer=request.headers.get('authorization','')
    cookie=request.cookies.get(COOKIE)
    if bearer.startswith('Bearer '):
        family=await revoke_access(db,bearer[7:],request)
        if cookie_family(cookie)==family:clear_cookie(response)
        return
    explicit = bool(payload and payload.refresh_token)
    token = payload.refresh_token if explicit else cookie
    if not token:return
    if not explicit:
        state=await inspect_session(db,token,request)
        require_context(SimpleNamespace(user_id=state['user_id'],family_id=state['session_id']),payload.expected_user_id if payload else None,payload.expected_session_id if payload else None)
    await revoke(db, token, request, explicit)
    if cookie_family(token)==cookie_family(cookie):clear_cookie(response)
