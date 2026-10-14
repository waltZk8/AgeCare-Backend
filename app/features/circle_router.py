"""Chat y acceso al círculo: cada operación valida membresía en servidor."""
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit
from app.features.email_confirmation import token_digest
from app.models.circle import CircleInvitation, CircleMessage
from app.models.enums import RoleType
from app.models.patient_member import PatientMember
from app.models.user import User

router = APIRouter(tags=["circle"])

async def member(db: AsyncSession, patient_id: UUID, user: User, owner=False):
    membership = await db.scalar(select(PatientMember).where(PatientMember.patient_id == patient_id, PatientMember.user_id == user.id))
    if membership is None or (owner and not membership.is_owner):
        raise forbidden()
    return membership

def require_confirmed(user: User):
    if not user.email_verified:
        raise AppError(403, "EMAIL_NOT_VERIFIED", "Confirma tu correo antes de invitar o aceptar una invitación.")

class MessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=2000)

class InvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    role: RoleType

class AcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=128)

@router.get("/patients/{patient_id}/members")
async def members(patient_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await member(db, patient_id, user)
    rows = await db.execute(select(User.full_name, PatientMember.role, PatientMember.is_owner).join(PatientMember, PatientMember.user_id == User.id).where(PatientMember.patient_id == patient_id).order_by(User.full_name))
    return {"items": [{"full_name":name,"role":role.value,"is_owner":owner} for name,role,owner in rows.all()]}

@router.post("/patients/{patient_id}/invitations", status_code=201, dependencies=[Depends(simple_rate_limit(max_requests=5, window_seconds=60))])
async def invite(patient_id: UUID, payload: InvitationRequest, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await member(db, patient_id, user, owner=True)
    require_confirmed(user)
    if payload.email.casefold() == user.email.casefold():
        raise AppError(400, "SELF_INVITATION", "Ya perteneces a este círculo.")
    token = secrets.token_urlsafe(32)
    expiry = datetime.now(timezone.utc) + timedelta(days=7)
    db.add(CircleInvitation(patient_id=patient_id,created_by=user.id,email=payload.email,role=payload.role,token_hash=token_digest(token),expires_at=expiry))
    await db.commit()
    return {"token":token,"expires_at":expiry,"role":payload.role.value}

@router.post("/invitations/accept", dependencies=[Depends(simple_rate_limit(max_requests=10, window_seconds=60))])
async def accept(payload: AcceptRequest, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_confirmed(user)
    now = datetime.now(timezone.utc)
    invitation = await db.scalar(select(CircleInvitation).where(CircleInvitation.token_hash == token_digest(payload.token),CircleInvitation.accepted_at.is_(None),CircleInvitation.expires_at > now).with_for_update())
    if invitation is None or invitation.email.casefold() != user.email.casefold():
        raise AppError(400, "INVALID_INVITATION", "La invitación no es válida para esta cuenta o ya venció.")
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
    await member(db, patient_id, user)
    rows = await db.execute(select(CircleMessage,User.full_name).join(User,User.id == CircleMessage.author_id).where(CircleMessage.patient_id == patient_id).order_by(CircleMessage.created_at.desc(),CircleMessage.id.desc()).offset((page-1)*page_size).limit(page_size))
    return {"items":[{"message_id":message.id,"author":name,"author_role":message.author_role.value,"text":message.text,"created_at":message.created_at,"is_mine":message.author_id == user.id} for message,name in reversed(rows.all())],"page":page}

@router.post("/patients/{patient_id}/messages",status_code=201,dependencies=[Depends(simple_rate_limit(max_requests=30,window_seconds=60))])
async def send(patient_id: UUID,payload: MessageRequest,db: AsyncSession = Depends(get_db),user: User = Depends(get_current_user)):
    membership = await member(db,patient_id,user)
    message = CircleMessage(patient_id=patient_id,author_id=user.id,author_role=membership.role,text=payload.text)
    db.add(message)
    await db.commit()
    await db.refresh(message)
    return {"message_id":message.id,"created_at":message.created_at}
