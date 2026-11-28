"""Bandeja privada derivada de registros reales; no inventa eventos ni envía PHI al push."""
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, or_, func, text
from sqlalchemy.exc import IntegrityError
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.config import get_settings
from app.core.capabilities import capabilities
from app.core.exceptions import not_found
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.circle import CircleMessage, CircleInvitation
from app.models.shared_care import CareControl
from app.models.routine import RoutineActivity
from app.models.marketplace import CareInquiry, InquiryMessage
from app.models.product import NoticeRead
from app.models.mobile_notices import HelpAlert
from app.features.help_alerts import HELP_RECIPIENT_ROLES

router=APIRouter(prefix='/notifications',tags=['notifications'])


async def feed(db,user):
    now=datetime.now(timezone.utc)
    since=now-timedelta(days=14)
    memberships=(await db.execute(select(PatientMember,Patient).join(Patient,Patient.id==PatientMember.patient_id).where(PatientMember.user_id==user.id,Patient.archived_at.is_(None)).limit(100))).all()
    contexts={patient.id:{'patient_id':str(patient.id),'full_name':patient.full_name,'role':m.role.value,'is_owner':m.is_owner,'capabilities':capabilities(m)} for m,patient in memberships}
    items=[]
    def add(key,title,view,created,patient_id=None):
        instant=created.replace(tzinfo=timezone.utc) if created.tzinfo is None else created
        items.append({'key':key,'title':title,'view':view,'created_at':instant,'patient_context':contexts.get(patient_id)})
    ids=list(contexts)
    if ids:
        messages=await db.scalars(select(CircleMessage).where(CircleMessage.patient_id.in_(ids),CircleMessage.author_id!=user.id,CircleMessage.created_at>=since).order_by(CircleMessage.created_at.desc()).limit(30))
        for row in messages:add('chat:'+str(row.id),'Nuevo mensaje en tu círculo','chat',row.created_at,row.patient_id)
        control_ids=[UUID(c['patient_id']) for c in contexts.values() if c['role']!='elder']
        controls=await db.scalars(select(CareControl).where(CareControl.patient_id.in_(control_ids),CareControl.author_id!=user.id,CareControl.created_at>=since).order_by(CareControl.created_at.desc()).limit(20))
        for row in controls:add(f'control:{row.id}:{row.version}','Control compartido actualizado','calendar',row.created_at,row.patient_id)
        routine_ids=[UUID(key['patient_id']) for key in contexts.values() if 'routine.read' in key['capabilities']]
        if routine_ids:
            routine=await db.scalars(select(RoutineActivity).where(RoutineActivity.patient_id.in_(routine_ids),or_(RoutineActivity.created_at>=since,(RoutineActivity.scheduled_at>=now-timedelta(minutes=15))&(RoutineActivity.scheduled_at<=now+timedelta(hours=1))),RoutineActivity.completed_at.is_(None)).order_by(RoutineActivity.scheduled_at).limit(30))
            for row in routine:add(f'routine:{row.id}:{row.version}','Actividad pendiente en tu rutina','routine',row.created_at,row.patient_id)
    help_ids = [patient.id for m, patient in memberships if m.role in HELP_RECIPIENT_ROLES]
    if help_ids:
        help_alerts = await db.scalars(select(HelpAlert).where(
            HelpAlert.patient_id.in_(help_ids), HelpAlert.author_id != user.id, HelpAlert.created_at >= since,
        ).order_by(HelpAlert.created_at.desc()).limit(30))
        for row in help_alerts:
            add(f"help:{row.id}", "Pidieron ayuda en tu círculo", "chat", row.created_at, row.patient_id)
        completions = await db.scalars(select(RoutineActivity).where(
            RoutineActivity.patient_id.in_(help_ids), RoutineActivity.completed_by != user.id,
            RoutineActivity.completed_at >= since,
        ).order_by(RoutineActivity.completed_at.desc()).limit(30))
        for row in completions:
            add(f"done:{row.id}:{row.version}", "Actividad realizada", "routine", row.completed_at, row.patient_id)
    if user.profile_role in (RoleType.FAMILY,RoleType.CAREGIVER):
        messages=await db.scalars(select(InquiryMessage).join(CareInquiry,CareInquiry.id==InquiryMessage.inquiry_id).where(or_(CareInquiry.family_id==user.id,CareInquiry.caregiver_id==user.id),InquiryMessage.author_id!=user.id,InquiryMessage.created_at>=since).order_by(InquiryMessage.created_at.desc()).limit(20))
        for row in messages:add('inquiry:'+str(row.id),'Nueva respuesta en tus consultas','marketplace',row.created_at)
    invitations=await db.scalars(select(CircleInvitation).join(Patient,Patient.id==CircleInvitation.patient_id).where(Patient.archived_at.is_(None),func.lower(CircleInvitation.email)==user.email.casefold(),CircleInvitation.accepted_at.is_(None),CircleInvitation.expires_at>now).limit(10))
    for row in invitations:add('invitation:'+str(row.id),'Tienes una invitación: revisa el código recibido','account',row.expires_at-timedelta(days=7))
    if len(get_settings().support_bridge_key.get_secret_value()) >= 32:
        replies = await db.execute(
            text("SELECT id,replied_at FROM support_tickets WHERE user_id=:user_id AND replied_at>=:since ORDER BY replied_at DESC LIMIT 20"),
            {"user_id": user.id, "since": since},
        )
        for ticket_id, replied_at in replies:
            add(f"support:{ticket_id}", "Tienes una respuesta de soporte", "support", replied_at)
    items.sort(key=lambda item:(item['created_at'],item['key']),reverse=True)
    items=items[:100]
    keys=[row['key'] for row in items]
    reads=set(await db.scalars(select(NoticeRead.notice_key).where(NoticeRead.user_id==user.id,NoticeRead.notice_key.in_(keys)))) if keys else set()
    for item in items:item['read']=item['key'] in reads
    return items


@router.get('')
async def notices(response:Response,db=Depends(get_db),user=Depends(get_current_user)):
    response.headers['Cache-Control']='private, no-store'
    items=await feed(db,user)
    return {'items':items,'unread':sum(not item['read'] for item in items),'scope':'Últimos 14 días y actividades pendientes; hasta 100 avisos.'}


class ReadNotice(BaseModel):
    model_config=ConfigDict(extra='forbid')
    key:str=Field(min_length=5,max_length=120,pattern=r'^[a-z]+:[0-9a-f-]+(?::[0-9]+)?$')


@router.post('/read')
async def read_notice(payload:ReadNotice,db=Depends(get_db),user=Depends(get_current_user)):
    if payload.key not in {item['key'] for item in await feed(db,user)}:
        raise not_found()
    if await db.get(NoticeRead,(user.id,payload.key)) is None:
        db.add(NoticeRead(user_id=user.id,notice_key=payload.key))
        try:await db.commit()
        except IntegrityError:await db.rollback()
    return {'read':True}
