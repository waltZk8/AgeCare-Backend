"""Chat y acceso al círculo: cada operación valida membresía en servidor."""
import logging
import secrets
import hashlib
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, Query, BackgroundTasks, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import delete, select, update, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit, check_rate_limit
from app.features.email_confirmation import token_digest
from app.features.elder_pairing import cancel_active_pairing, require_pairing_owner, revoke_elder_sessions
from app.models.circle import CircleInvitation, CircleMessage, CircleAttachment
from app.models.enums import RoleType
from app.models.patient_member import PatientMember
from app.models.user import User
from app.features.patients.service import ensure_family_circle_available
from app.models.patient import Patient
from app.core.capabilities import require_capability, capabilities
from app.features.moderation_removals import visible
from app.features.invitation_delivery import send_invitation
from app.features.push import notify_members, notify_user

router = APIRouter(tags=["circle"])
logger = logging.getLogger("agecare.invitations")

async def member(db: AsyncSession, patient_id: UUID, user: User, owner=False,lock=False):
    if lock:
        active=await db.scalar(select(Patient.id).where(Patient.id==patient_id,Patient.archived_at.is_(None)).with_for_update())
        if active is None:raise forbidden("La ficha está archivada o ya no está disponible.")
    membership = await db.scalar(select(PatientMember).join(Patient,Patient.id==PatientMember.patient_id).where(PatientMember.patient_id == patient_id,PatientMember.user_id == user.id,Patient.archived_at.is_(None)))
    if membership is None or (owner and not membership.is_owner):
        raise forbidden()
    return membership

def require_confirmed(user: User):
    if not user.email_verified:
        raise AppError(403, "EMAIL_NOT_VERIFIED", "Confirma tu correo antes de invitar o aceptar una invitación.")

class MessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=2000)
    client_id: UUID | None = None

class InvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    role: RoleType

class AcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=12, max_length=128)
    expected_patient_id: UUID | None = None

@router.get('/patients/{patient_id}/caregiver-contacts')
async def caregiver_contacts(patient_id: UUID,response: Response,db: AsyncSession=Depends(get_db),user: User=Depends(get_current_user)):
    await member(db,patient_id,user)
    response.headers['Cache-Control']='private, no-store'
    rows=await db.execute(select(User.full_name,User.phone).join(PatientMember,PatientMember.user_id==User.id).where(PatientMember.patient_id==patient_id,PatientMember.role==RoleType.CAREGIVER,User.phone.is_not(None)).order_by(User.full_name))
    return {'items':[{'name':name,'phone':phone} for name,phone in rows if phone and phone.strip()]}

@router.get("/patients/{patient_id}/members")
async def members(patient_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    manager = _can_remove(await member(db, patient_id, user))
    rows = await db.execute(select(User.full_name, PatientMember.role, PatientMember.is_owner, PatientMember.id).join(PatientMember, PatientMember.user_id == User.id).where(PatientMember.patient_id == patient_id).order_by(User.full_name))
    # El identificador solo viaja a quien puede sacar a esa persona.
    return {"items": [{"full_name":name,"role":role.value,"is_owner":owner} | ({"member_id":ident} if manager and not owner else {}) for name,role,owner,ident in rows.all()]}


def _can_remove(membership: PatientMember) -> bool:
    return membership.is_owner and membership.role == RoleType.FAMILY


async def _close_elder_links(db: AsyncSession, patient_id: UUID, now: datetime):
    await cancel_active_pairing(db, patient_id, now)
    # Sin la persona mayor nadie podría revocar su consentimiento del reloj.
    from app.features.spike_integration import close_consent, open_consent  # evita import circular
    consent = await open_consent(db, patient_id)
    if consent is not None:
        await close_consent(db, consent)


@router.delete("/patients/{patient_id}/members/elder", status_code=204)
async def remove_elder(
    patient_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
):
    await require_pairing_owner(db, patient_id, user, lock=True)
    rows = (await db.execute(select(PatientMember.id, PatientMember.user_id).where(
        PatientMember.patient_id == patient_id,
        PatientMember.role == RoleType.ELDER,
        PatientMember.is_owner.is_(False),
    ).limit(2))).all()
    if not rows:
        raise not_found()
    if len(rows) != 1:
        raise AppError(409, "ELDER_ALREADY_LINKED", "Hay más de un adulto mayor vinculado a la ficha.")
    target = rows[0]
    await db.scalar(select(User.id).where(User.id == target.user_id).with_for_update(of=User))
    now = datetime.now(timezone.utc)
    await revoke_elder_sessions(db, target.user_id, now)
    await _close_elder_links(db, patient_id, now)
    await db.execute(delete(PatientMember).where(PatientMember.id == target.id))
    await db.commit()
    return Response(status_code=204)


@router.delete("/patients/{patient_id}/members/{member_id}", status_code=204,
               dependencies=[Depends(simple_rate_limit(max_requests=20, window_seconds=60))])
async def remove_member(
    patient_id: UUID, member_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
):
    """La familia titular saca a un integrante. Lo que registró se conserva."""
    if not _can_remove(await member(db, patient_id, user, owner=True, lock=True)):
        raise forbidden()
    target = (await db.execute(select(
        PatientMember.id, PatientMember.user_id, PatientMember.role, PatientMember.is_owner,
        User.email, User.account_kind,
    ).join(User, User.id == PatientMember.user_id).where(
        PatientMember.id == member_id, PatientMember.patient_id == patient_id,
    ))).one_or_none()
    if target is None:
        raise not_found()
    if target.is_owner:
        raise AppError(409, "OWNER_CANNOT_BE_REMOVED", "No se puede sacar a la persona responsable de la ficha.")
    now = datetime.now(timezone.utc)
    if target.role == RoleType.ELDER:
        # La cuenta creada por QR solo existe para esta ficha.
        if target.account_kind == "assisted":
            await db.scalar(select(User.id).where(User.id == target.user_id).with_for_update(of=User))
            await revoke_elder_sessions(db, target.user_id, now)
        await _close_elder_links(db, patient_id, now)
    # Una invitación pendiente no debe devolverle el acceso.
    await db.execute(update(CircleInvitation).where(
        CircleInvitation.patient_id == patient_id,
        func.lower(CircleInvitation.email) == target.email.lower(),
        CircleInvitation.accepted_at.is_(None),
    ).values(expires_at=now))
    await db.execute(delete(PatientMember).where(PatientMember.id == target.id))
    await db.commit()
    logger.info("member_removed patient_id=%s member_user_id=%s by=%s", patient_id, target.user_id, user.id)
    return Response(status_code=204)


@router.post("/patients/{patient_id}/invitations", status_code=201, dependencies=[Depends(simple_rate_limit(max_requests=5, window_seconds=60))])
async def invite(patient_id: UUID, payload: InvitationRequest, background_tasks:BackgroundTasks, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_capability(await member(db, patient_id, user, owner=True,lock=True), 'circle.invite')
    require_confirmed(user)
    if payload.email.casefold() == user.email.casefold():
        raise AppError(400, "SELF_INVITATION", "Ya perteneces a este círculo.")
    await db.scalar(select(Patient.id).where(Patient.id==patient_id).with_for_update())
    existing_user = await db.scalar(select(User).where(func.lower(User.email) == payload.email.casefold()))
    if existing_user:
        if existing_user.profile_role != payload.role:
            raise AppError(409, 'INVITATION_PROFILE_MISMATCH', 'El perfil de esa cuenta no coincide con el rol elegido. Revisa el correo y el rol de la invitación.')
        existing_member = await db.scalar(select(PatientMember.id).where(PatientMember.patient_id == patient_id, PatientMember.user_id == existing_user.id))
        if existing_member:
            raise AppError(409, 'ALREADY_MEMBER', 'Esta cuenta ya forma parte del círculo.')
    token = f'{secrets.randbelow(10**12):012d}' if request.headers.get('X-AgeCare-Client') == 'mobile' else secrets.token_urlsafe(32)
    expiry = datetime.now(timezone.utc) + timedelta(days=7)
    await db.execute(update(CircleInvitation).where(CircleInvitation.patient_id==patient_id,func.lower(CircleInvitation.email)==payload.email.casefold(),CircleInvitation.accepted_at.is_(None)).values(expires_at=datetime.now(timezone.utc)))
    invitation=CircleInvitation(patient_id=patient_id,created_by=user.id,email=payload.email,role=payload.role,token_hash=token_digest(token),expires_at=expiry)
    db.add(invitation)
    await db.commit()
    patient = await db.get(Patient, patient_id)
    delivery = await send_invitation(str(payload.email), patient.full_name, payload.role.value, token)
    invitation.delivery_status=delivery
    invitation.last_sent_at=datetime.now(timezone.utc)
    await db.commit()
    if existing_user:
        background_tasks.add_task(notify_user,existing_user.id)
    return {"token":token,"expires_at":expiry,"role":payload.role.value,'delivery_status':delivery}

@router.get('/patients/{patient_id}/invitations')
async def invitation_list(patient_id:UUID,page:int=Query(1,ge=1),db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    await member(db,patient_id,user,owner=True)
    rows=await db.scalars(select(CircleInvitation).where(CircleInvitation.patient_id==patient_id).order_by(CircleInvitation.expires_at.desc()).offset((page-1)*20).limit(20))
    now=datetime.now(timezone.utc)
    return {'items':[{'invitation_id':r.id,'email':r.email,'role':r.role.value,'status':'accepted' if r.accepted_at else 'expired' if r.expires_at.replace(tzinfo=r.expires_at.tzinfo or timezone.utc)<=now else 'pending','expires_at':r.expires_at,'delivery_status':r.delivery_status,'last_sent_at':r.last_sent_at} for r in rows],'page':page}

@router.post('/invitations/preview',dependencies=[Depends(simple_rate_limit(max_requests=10,window_seconds=60))])
async def preview_invitation(payload:AcceptRequest,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    require_confirmed(user)
    row=await db.scalar(select(CircleInvitation).where(CircleInvitation.token_hash==token_digest(payload.token),CircleInvitation.accepted_at.is_(None),CircleInvitation.declined_at.is_(None),CircleInvitation.expires_at>datetime.now(timezone.utc)))
    if row is None or row.email.casefold()!=user.email.casefold():
        raise AppError(400,'INVALID_INVITATION','La invitación no es válida para esta cuenta o ya venció.')
    patient=await db.scalar(select(Patient).where(Patient.id==row.patient_id,Patient.archived_at.is_(None)))
    if patient is None:raise AppError(409,'PATIENT_ARCHIVED','El responsable debe restaurar la ficha y enviar una nueva invitación.')
    if row.role!=user.profile_role:raise AppError(409,'INVITATION_PROFILE_MISMATCH','El perfil de tu cuenta no coincide con el perfil invitado.')
    owner=await db.scalar(select(User.full_name).where(User.id==row.created_by))
    return {'patient_id':patient.id,'patient_name':patient.full_name,'responsible_name':owner,'role':row.role.value,'account_name':user.full_name,'account_email':user.email,'expires_at':row.expires_at}

@router.post("/invitations/accept", dependencies=[Depends(simple_rate_limit(max_requests=10, window_seconds=60))])
async def accept(payload: AcceptRequest, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_confirmed(user)
    candidate = await db.scalar(select(CircleInvitation).where(CircleInvitation.token_hash == token_digest(payload.token)))
    return await _accept_invitation(db, user, candidate, expected_patient_id=payload.expected_patient_id)


def _unavailable_invitation(by_id: bool):
    if by_id:
        return not_found()
    return AppError(400, 'INVALID_INVITATION', 'La invitación no es válida para esta cuenta o ya venció.')


def _belongs_to(invitation: CircleInvitation, user: User) -> bool:
    # Preserve the existing token flow's casefold comparison (no implicit trim).
    return invitation.email.casefold() == user.email.casefold() and invitation.role == user.profile_role


def _pending(invitation: CircleInvitation) -> bool:
    expiry = invitation.expires_at.replace(tzinfo=invitation.expires_at.tzinfo or timezone.utc)
    return invitation.accepted_at is None and invitation.declined_at is None and expiry > datetime.now(timezone.utc)


async def _accept_invitation(db: AsyncSession, user: User, candidate: CircleInvitation | None,
                             *, by_id=False, expected_patient_id=None):
    if candidate is None or candidate.email.casefold() != user.email.casefold():
        raise _unavailable_invitation(by_id)
    if by_id and (not _belongs_to(candidate, user) or not _pending(candidate)):
        raise _unavailable_invitation(True)
    if expected_patient_id is not None and expected_patient_id != candidate.patient_id:
        raise AppError(409, 'INVITATION_CONTEXT_CHANGED', 'La invitación cambió. Revisa nuevamente la persona y el círculo.')
    # All acceptance paths lock patient -> user -> invitation, including competing elders.
    active = await db.scalar(select(Patient.id).where(Patient.id == candidate.patient_id, Patient.archived_at.is_(None)).with_for_update())
    if active is None:
        raise AppError(409, 'PATIENT_ARCHIVED', 'Esta ficha está archivada. El responsable debe restaurarla antes de incorporar integrantes.')
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    invitation = await db.scalar(select(CircleInvitation).where(
        CircleInvitation.id == candidate.id, CircleInvitation.accepted_at.is_(None),
        CircleInvitation.declined_at.is_(None), CircleInvitation.expires_at > datetime.now(timezone.utc)
    ).with_for_update().execution_options(populate_existing=True))
    if invitation is None or invitation.email.casefold() != user.email.casefold():
        raise _unavailable_invitation(by_id)
    if invitation.role != user.profile_role:
        if by_id:
            raise _unavailable_invitation(True)
        raise AppError(409, 'INVITATION_PROFILE_MISMATCH', 'Esta invitación corresponde a otro perfil. Inicia sesión con la cuenta y el perfil que fueron invitados.')
    if invitation.role == RoleType.ELDER:
        await db.scalar(select(Patient.id).where(Patient.id == invitation.patient_id).with_for_update())
        linked = await db.scalar(select(PatientMember.id).where(PatientMember.user_id == user.id, PatientMember.role == RoleType.ELDER, PatientMember.patient_id != invitation.patient_id))
        occupied = await db.scalar(select(PatientMember.id).where(PatientMember.patient_id == invitation.patient_id, PatientMember.role == RoleType.ELDER, PatientMember.user_id != user.id))
        if linked or occupied:
            raise AppError(409, 'ELDER_ALREADY_LINKED', 'La cuenta o la ficha ya tiene una vinculación de adulto mayor. El familiar responsable debe revisar la identidad antes de continuar.')
    existing = await db.scalar(select(PatientMember).where(PatientMember.patient_id == invitation.patient_id,PatientMember.user_id == user.id))
    if existing:
        raise AppError(409, "ALREADY_MEMBER", "Ya perteneces a este círculo. Tu rol actual se conserva.")
    if user.profile_role == RoleType.FAMILY:
        await ensure_family_circle_available(db, [user.id], except_patient=invitation.patient_id)
    db.add(PatientMember(patient_id=invitation.patient_id,user_id=user.id,role=invitation.role,is_owner=False))
    invitation.accepted_at = datetime.now(timezone.utc)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError(409, "ALREADY_MEMBER", "Ya perteneces a este círculo.")
    logger.info("invitation_accepted invitation_id=%s patient_id=%s user_id=%s", invitation.id, invitation.patient_id, user.id)
    return {"patient_id":invitation.patient_id,"role":invitation.role.value}

def _invitation_limit(max_requests: int, *, per_id=False):
    ip_limit = simple_rate_limit(max_requests=max_requests, window_seconds=60)

    async def dependency(request: Request, user: User = Depends(get_current_user)):
        require_confirmed(user)
        await ip_limit(request)
        route = request.scope['route'].path
        # User bucket caps ID rotation; additional ID bucket caps retries of one invitation.
        check_rate_limit((request.method, route, str(user.id)), max_requests, 60)
        if per_id:
            check_rate_limit((request.method, route, str(user.id), str(request.path_params['invitation_id'])), max_requests, 60)
    return dependency


@router.get('/invitations/pending', dependencies=[Depends(_invitation_limit(20))])
async def pending_invitations(response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_confirmed(user)
    # casefold in Python preserves exactly the token flow's Unicode semantics.
    rows = await db.stream(select(CircleInvitation.id, CircleInvitation.email,
        CircleInvitation.role, CircleInvitation.expires_at,
        Patient.full_name.label('patient_name'), User.full_name.label('responsible_name'))
        .join(Patient, Patient.id == CircleInvitation.patient_id)
        .join(User, User.id == CircleInvitation.created_by)
        .where(CircleInvitation.accepted_at.is_(None), CircleInvitation.declined_at.is_(None),
               CircleInvitation.expires_at > datetime.now(timezone.utc), CircleInvitation.role == user.profile_role,
               Patient.archived_at.is_(None))
        .order_by(CircleInvitation.expires_at.asc(), CircleInvitation.id.asc())
        .execution_options(yield_per=100))
    items = []
    try:
        async for invitation in rows:
            if _belongs_to(invitation, user):
                items.append({'invitation_id': invitation.id, 'patient_name': invitation.patient_name,
                              'responsible_name': invitation.responsible_name, 'role': invitation.role.value,
                              'expires_at': invitation.expires_at})
                if len(items) == 10:
                    break
    finally:
        await rows.close()
    response.headers['Cache-Control'] = 'private, no-store'
    return {'items': items}


@router.post('/invitations/{invitation_id}/accept', dependencies=[Depends(_invitation_limit(20, per_id=True))])
async def accept_invitation_by_id(invitation_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_confirmed(user)
    candidate = await db.get(CircleInvitation, invitation_id)
    return await _accept_invitation(db, user, candidate, by_id=True)


@router.post('/invitations/{invitation_id}/decline', dependencies=[Depends(_invitation_limit(20, per_id=True))])
async def decline_invitation(invitation_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_confirmed(user)
    invitation = await db.scalar(select(CircleInvitation).where(CircleInvitation.id == invitation_id)
        .with_for_update().execution_options(populate_existing=True))
    if invitation is None or not _belongs_to(invitation, user) or not _pending(invitation):
        raise not_found()
    invitation.declined_at = datetime.now(timezone.utc)
    await db.commit()
    logger.info("invitation_declined invitation_id=%s user_id=%s", invitation.id, user.id)
    return {'invitation_id': invitation.id}


@router.get("/patients/{patient_id}/messages")
async def messages(patient_id: UUID, page: int = Query(1,ge=1), page_size: int = Query(30,ge=1,le=100), db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    require_capability(membership, 'chat.read')
    rows = await db.execute(select(CircleMessage,User.full_name,CircleAttachment).join(User,User.id == CircleMessage.author_id).outerjoin(CircleAttachment,CircleAttachment.message_id==CircleMessage.id).where(CircleMessage.patient_id == patient_id,visible('chat_message',CircleMessage.id)).order_by(CircleMessage.created_at.desc(),CircleMessage.id.desc()).offset((page-1)*page_size).limit(page_size))
    return {"items":[{"message_id":message.id,"author":'Asistente AgeCare' if message.is_assistant else name,"is_assistant":message.is_assistant,"author_role":message.author_role.value,"text":message.text,"created_at":message.created_at,"is_mine":message.author_id == user.id and not message.is_assistant,"attachment":{'kind':attachment.kind,'size_bytes':attachment.size_bytes,'duration_ms':attachment.duration_ms,'can_view':attachment.kind!='image' or 'photos.read' in capabilities(membership)} if attachment else None} for message,name,attachment in reversed(rows.all())],"page":page,'can_send':'chat.write' in capabilities(membership)}

@router.post("/patients/{patient_id}/messages",status_code=201,dependencies=[Depends(simple_rate_limit(max_requests=30,window_seconds=60))])
async def send(patient_id: UUID,payload: MessageRequest,background_tasks:BackgroundTasks,db: AsyncSession = Depends(get_db),user: User = Depends(get_current_user)):
    membership = await member(db,patient_id,user,lock=True)
    require_capability(membership, 'chat.write')
    if payload.client_id:
        await db.scalar(select(User.id).where(User.id==user.id).with_for_update())
        old=await db.scalar(select(CircleMessage).where(CircleMessage.author_id==user.id,CircleMessage.client_id==payload.client_id))
        if old:
            if old.patient_id!=patient_id or old.text!=payload.text or old.request_hash is not None:raise AppError(409,'MESSAGE_REUSED','Este envío ya corresponde a otro contenido.')
            return {'message_id':old.id,'created_at':old.created_at}
    message = CircleMessage(patient_id=patient_id,author_id=user.id,author_role=membership.role,text=payload.text,client_id=payload.client_id)
    db.add(message)
    await db.commit()
    await db.refresh(message)
    background_tasks.add_task(notify_members,patient_id,user.id,'chat.read','chat',resource_id=message.id)
    # Importación diferida: el asistente usa módulos que importan este router.
    from app.features.assistant_router import MENTION, reply_in_chat
    if MENTION.search(payload.text):
        background_tasks.add_task(reply_in_chat,db.bind,patient_id,user.id,payload.text)
    return {"message_id":message.id,"created_at":message.created_at}
