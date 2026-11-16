"""Chat y acceso al círculo: cada operación valida membresía en servidor."""
import secrets
import hashlib
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, Query, BackgroundTasks, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import select, update, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit
from app.features.email_confirmation import is_mobile, token_digest
from app.models.circle import CircleInvitation, CircleMessage, CircleAttachment
from app.models.enums import RoleType
from app.models.patient_member import PatientMember
from app.models.user import User
from app.models.patient import Patient
from app.core.capabilities import require_capability, capabilities
from app.core.config import get_settings
from app.features.invitation_delivery import send_invitation
from app.features.push import notify_members, notify_user

router = APIRouter(tags=["circle"])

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

@router.get("/patients/{patient_id}/members")
async def members(patient_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await member(db, patient_id, user)
    rows = await db.execute(select(User.full_name, PatientMember.role, PatientMember.is_owner).join(PatientMember, PatientMember.user_id == User.id).where(PatientMember.patient_id == patient_id).order_by(User.full_name))
    return {"items": [{"full_name":name,"role":role.value,"is_owner":owner} for name,role,owner in rows.all()]}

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
    token = f'{secrets.randbelow(10**12):012d}' if is_mobile(request) else secrets.token_urlsafe(32)
    expiry = datetime.now(timezone.utc) + timedelta(days=7)
    await db.execute(update(CircleInvitation).where(CircleInvitation.patient_id==patient_id,func.lower(CircleInvitation.email)==payload.email.casefold(),CircleInvitation.accepted_at.is_(None)).values(expires_at=datetime.now(timezone.utc)))
    invitation=CircleInvitation(patient_id=patient_id,created_by=user.id,email=payload.email,role=payload.role,token_hash=token_digest(token),expires_at=expiry)
    db.add(invitation)
    await db.commit()
    patient = await db.get(Patient, patient_id)
    settings = get_settings()
    url = '' if settings.mobile_only_onboarding else str(settings.app_public_url).rstrip('/') + '/conectado/#invitacion=' + token
    delivery = await send_invitation(str(payload.email), patient.full_name, payload.role.value, token, url)
    invitation.delivery_status=delivery
    invitation.last_sent_at=datetime.now(timezone.utc)
    await db.commit()
    if existing_user:
        background_tasks.add_task(notify_user,existing_user.id)
    return {"token":token,"expires_at":expiry,"role":payload.role.value,'invitation_url':url,'delivery_status':delivery}

@router.get('/patients/{patient_id}/invitations')
async def invitation_list(patient_id:UUID,page:int=Query(1,ge=1),db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    await member(db,patient_id,user,owner=True)
    rows=await db.scalars(select(CircleInvitation).where(CircleInvitation.patient_id==patient_id).order_by(CircleInvitation.expires_at.desc()).offset((page-1)*20).limit(20))
    now=datetime.now(timezone.utc)
    return {'items':[{'invitation_id':r.id,'email':r.email,'role':r.role.value,'status':'accepted' if r.accepted_at else 'expired' if r.expires_at.replace(tzinfo=r.expires_at.tzinfo or timezone.utc)<=now else 'pending','expires_at':r.expires_at,'delivery_status':r.delivery_status,'last_sent_at':r.last_sent_at} for r in rows],'page':page}

@router.post('/invitations/preview',dependencies=[Depends(simple_rate_limit(max_requests=10,window_seconds=60))])
async def preview_invitation(payload:AcceptRequest,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    require_confirmed(user)
    row=await db.scalar(select(CircleInvitation).where(CircleInvitation.token_hash==token_digest(payload.token),CircleInvitation.accepted_at.is_(None),CircleInvitation.expires_at>datetime.now(timezone.utc)))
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
    now = datetime.now(timezone.utc)
    candidate=await db.scalar(select(CircleInvitation).where(CircleInvitation.token_hash==token_digest(payload.token)))
    if candidate is None or candidate.email.casefold()!=user.email.casefold():
        raise AppError(400, 'INVALID_INVITATION', 'La invitación no es válida para esta cuenta o ya venció.')
    if payload.expected_patient_id is not None and payload.expected_patient_id!=candidate.patient_id:raise AppError(409,'INVITATION_CONTEXT_CHANGED','La invitación cambió. Revisa nuevamente la persona y el círculo.')
    active=await db.scalar(select(Patient.id).where(Patient.id==candidate.patient_id,Patient.archived_at.is_(None)).with_for_update())
    if active is None:raise AppError(409,'PATIENT_ARCHIVED','Esta ficha está archivada. El responsable debe restaurarla antes de incorporar integrantes.')
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    invitation = await db.scalar(select(CircleInvitation).where(CircleInvitation.token_hash == token_digest(payload.token),CircleInvitation.accepted_at.is_(None),CircleInvitation.expires_at > now).with_for_update())
    if invitation is None or invitation.email.casefold() != user.email.casefold():
        raise AppError(400, "INVALID_INVITATION", "La invitación no es válida para esta cuenta o ya venció.")
    if invitation.role != user.profile_role:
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
    db.add(PatientMember(patient_id=invitation.patient_id,user_id=user.id,role=invitation.role,is_owner=False))
    invitation.accepted_at = now
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError(409, "ALREADY_MEMBER", "Ya perteneces a este círculo.")
    return {"patient_id":invitation.patient_id,"role":invitation.role.value}

@router.get("/patients/{patient_id}/messages")
async def messages(patient_id: UUID, page: int = Query(1,ge=1), page_size: int = Query(30,ge=1,le=100), db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    rows = await db.execute(select(CircleMessage,User.full_name,CircleAttachment).join(User,User.id == CircleMessage.author_id).outerjoin(CircleAttachment,CircleAttachment.message_id==CircleMessage.id).where(CircleMessage.patient_id == patient_id).order_by(CircleMessage.created_at.desc(),CircleMessage.id.desc()).offset((page-1)*page_size).limit(page_size))
    return {"items":[{"message_id":message.id,"author":name,"author_role":message.author_role.value,"text":message.text,"created_at":message.created_at,"is_mine":message.author_id == user.id,"attachment":{'kind':attachment.kind,'size_bytes':attachment.size_bytes,'duration_ms':attachment.duration_ms,'can_view':attachment.kind!='image' or 'photos.read' in capabilities(membership)} if attachment else None} for message,name,attachment in reversed(rows.all())],"page":page,'can_send':'chat.write' in capabilities(membership)}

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
    background_tasks.add_task(notify_members,patient_id,user.id,'chat.read')
    return {"message_id":message.id,"created_at":message.created_at}
