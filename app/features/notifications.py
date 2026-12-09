"""Bandeja privada derivada de registros autorizados para la cuenta."""
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, select, or_, func, text
from sqlalchemy.exc import IntegrityError
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.config import get_settings
from app.core.capabilities import capabilities
from app.core.exceptions import not_found
from app.features.push_copy import actor_label
from app.features.moderation_removals import visible
from app.integrations.console_client import configured as console_configured
from app.models.enums import RoleType
from app.models.user import User
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.circle import CircleAttachment, CircleMessage, CircleInvitation
from app.models.shared_care import CareControl, CirclePhoto, ControlAttachment
from app.models.routine import RoutineActivity
from app.models.marketplace import CareInquiry, InquiryMessage
from app.models.product import NoticeRead
from app.models.mobile_notices import HelpAlert
from app.models.dose_alert import DoseAlert
from app.features.help_alerts import HELP_RECIPIENT_ROLES, help_eligible, help_open

router=APIRouter(prefix='/notifications',tags=['notifications'])


def snippet(text):
    clean = ' '.join(text.split()) if text else ''
    return (clean[:119] + '…' if len(clean) > 120 else clean) or None



async def feed(db,user):
    now=datetime.now(timezone.utc)
    since=now-timedelta(days=14)
    memberships=(await db.execute(select(PatientMember,Patient).join(Patient,Patient.id==PatientMember.patient_id).where(PatientMember.user_id==user.id,Patient.archived_at.is_(None)).limit(100))).all()
    contexts={patient.id:{'patient_id':str(patient.id),'full_name':patient.full_name,'role':m.role.value,'is_owner':m.is_owner,'capabilities':capabilities(m)} for m,patient in memberships}
    items=[]
    def add(key,title,view,created,patient_id=None, *, body=None):
        instant=created.replace(tzinfo=timezone.utc) if created.tzinfo is None else created
        items.append({'key':key,'title':title,'view':view,'created_at':instant,'patient_context':contexts.get(patient_id), 'body': snippet(body)})
    ids=list(contexts)
    if ids:
        roles = {(m.patient_id, m.user_id): m.role for m in await db.scalars(
            select(PatientMember).where(PatientMember.patient_id.in_(ids)))}

        def author(patient_id, author_id, name):
            return actor_label(roles.get((patient_id, author_id)), name)
        chat_ids = [patient.id for m, patient in memberships if 'chat.read' in capabilities(m)]
        if chat_ids:
            messages = await db.execute(select(CircleMessage, User.full_name, CircleAttachment.kind)
                .join(User, User.id == CircleMessage.author_id)
                .outerjoin(CircleAttachment, CircleAttachment.message_id == CircleMessage.id)
                .where(CircleMessage.patient_id.in_(chat_ids), CircleMessage.author_id != user.id,
                       CircleMessage.created_at >= since, visible('chat_message', CircleMessage.id))
                .order_by(CircleMessage.created_at.desc()).limit(30))
            for row, name, attachment in messages:
                label = 'Asistente de AgeCare' if row.is_assistant else actor_label(row.author_role, name)
                body = row.text or {'audio': 'Envió un audio', 'image': 'Envió una foto'}.get(attachment, 'Envió un mensaje')
                add(f'chat:{row.id}', label, 'chat', row.created_at, row.patient_id, body=body)
        control_ids=[UUID(c['patient_id']) for c in contexts.values() if c['role']!='elder']
        editor = func.coalesce(CareControl.edited_by_id, CareControl.author_id)
        controls = await db.execute(select(CareControl, User.full_name)
            .outerjoin(User, User.id == editor)
            .where(CareControl.patient_id.in_(control_ids), editor != user.id,
                   func.coalesce(CareControl.edited_at, CareControl.created_at) >= since)
            .order_by(func.coalesce(CareControl.edited_at, CareControl.created_at).desc()).limit(20))
        for row, name in controls:
            add(f'control:{row.id}:{row.version}',
                f'{author(row.patient_id, row.edited_by_id or row.author_id, name)} actualizó la bitácora',
                'calendar', row.edited_at or row.created_at, row.patient_id)
        for category, capability, label, view in (
            ('general', 'photos.read', 'subió una foto a Recuerdos', 'photos'),
            ('clinical', 'clinical_photos.read', 'subió una foto clínica', 'calendar'),
        ):
            photo_ids = [p.id for m, p in memberships if capability in capabilities(m)]
            photos = await db.execute(select(CirclePhoto, User.full_name)
                .join(User, User.id == CirclePhoto.author_id)
                .where(CirclePhoto.patient_id.in_(photo_ids), CirclePhoto.category == category,
                       CirclePhoto.author_id != user.id, CirclePhoto.created_at >= since,
                       visible('photo', CirclePhoto.id))
                .order_by(CirclePhoto.created_at.desc()).limit(15))
            for photo, name in photos:
                add(f'photo:{photo.id}', f'{author(photo.patient_id, photo.author_id, name)} {label}',
                    view, photo.created_at, photo.patient_id)
        documents = await db.execute(select(ControlAttachment, CareControl.author_id, User.full_name)
            .join(CareControl, CareControl.id == ControlAttachment.control_id)
            .join(User, User.id == CareControl.author_id)
            .where(ControlAttachment.patient_id.in_(ids), CareControl.author_id != user.id,
                   ControlAttachment.created_at >= since, visible('photo', ControlAttachment.id))
            .order_by(ControlAttachment.created_at.desc()).limit(15))
        for document, author_id, name in documents:
            add(f'document:{document.id}', f'{author(document.patient_id, author_id, name)} agregó un documento',
                'calendar', document.created_at, document.patient_id)
        routine_ids=[UUID(key['patient_id']) for key in contexts.values() if 'routine.read' in key['capabilities']]
        if routine_ids:
            routine=await db.scalars(select(RoutineActivity).where(RoutineActivity.patient_id.in_(routine_ids),or_(RoutineActivity.created_at>=since,(RoutineActivity.scheduled_at>=now-timedelta(minutes=15))&(RoutineActivity.scheduled_at<=now+timedelta(hours=1))),RoutineActivity.completed_at.is_(None)).order_by(RoutineActivity.scheduled_at).limit(30))
            for row in routine:add(f'routine:{row.id}:{row.version}','Actividad pendiente en tu rutina','routine',row.created_at,row.patient_id)
    help_ids = [patient.id for m, patient in memberships if help_eligible(m)]
    dose_ids = [patient.id for m, patient in memberships if m.role in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR)]
    if dose_ids:
        alerts = await db.scalars(select(DoseAlert).where(DoseAlert.patient_id.in_(dose_ids), DoseAlert.attended_at.is_(None))
            .order_by(DoseAlert.detected_at.desc(), DoseAlert.id.desc()).limit(30))
        for alert in alerts:
            title = {
                'vital': 'Hay un signo vital fuera de rango',
                'fall': 'Hay un aviso de caída',
            }.get(alert.kind, 'Hay una toma de medicamento pendiente de confirmar')
            add(f'dose:{alert.id}', title, 'dose_alerts', alert.detected_at, alert.patient_id)
    if help_ids:
        help_alerts = await db.scalars(select(HelpAlert).where(
            HelpAlert.patient_id.in_(help_ids), HelpAlert.author_id != user.id, HelpAlert.created_at >= since,
        ).order_by(HelpAlert.created_at.desc()).limit(30))
        for row in help_alerts:
            person = await db.scalar(select(User.full_name).where(User.id == row.author_id))
            label = author(row.patient_id, row.author_id, person)
            view = 'help' if contexts[row.patient_id]['role'] == 'doctor' else 'chat'
            add(f"help:{row.id}", f"{label} pidió ayuda", view, row.created_at, row.patient_id)
            items[-1]["help_response"] = help_open(row, now)
    completion_ids = [patient.id for m, patient in memberships if m.role in HELP_RECIPIENT_ROLES]
    if completion_ids:
        completions = await db.scalars(select(RoutineActivity).where(
            RoutineActivity.patient_id.in_(completion_ids), RoutineActivity.completed_by != user.id,
            RoutineActivity.completed_at >= since,
        ).order_by(RoutineActivity.completed_at.desc()).limit(30))
        for row in completions:
            add(f"done:{row.id}:{row.version}", "Actividad realizada", "routine", row.completed_at, row.patient_id)
    if user.profile_role in (RoleType.FAMILY,RoleType.CAREGIVER):
        messages=await db.scalars(select(InquiryMessage).join(CareInquiry,CareInquiry.id==InquiryMessage.inquiry_id).where(or_(CareInquiry.family_id==user.id,CareInquiry.caregiver_id==user.id),InquiryMessage.author_id!=user.id,InquiryMessage.created_at>=since).order_by(InquiryMessage.created_at.desc()).limit(20))
        for row in messages:
            author_row = await db.get(User, row.author_id)
            label = actor_label(author_row.profile_role, author_row.full_name) if author_row else 'Integrante'
            add(f'inquiry:{row.id}', f'{label} respondió tu consulta', 'marketplace', row.created_at)
    invitations=await db.scalars(select(CircleInvitation).join(Patient,Patient.id==CircleInvitation.patient_id).where(Patient.archived_at.is_(None),func.lower(CircleInvitation.email)==user.email.casefold(),CircleInvitation.accepted_at.is_(None),CircleInvitation.expires_at>now).limit(10))
    for row in invitations:add('invitation:'+str(row.id),'Tienes una invitación: revisa el código recibido','account',row.expires_at-timedelta(days=7))
    integrated = console_configured()
    if integrated or len(get_settings().support_bridge_key.get_secret_value()) >= 32:
        replies = await db.execute(
            text("SELECT id,replied_at FROM support_tickets WHERE user_id=:user_id AND replied_at>=:since ORDER BY replied_at DESC LIMIT 20")
            .columns(replied_at=DateTime(timezone=True)),
            {"user_id": user.id, "since": since},
        )
        for ticket_id, replied_at in replies:
            # La marca de tiempo hace que cada respuesta nueva aparezca sin leer.
            add(f"support:{ticket_id}:{int(replied_at.timestamp())}", "Tienes una respuesta de soporte", "support", replied_at)
    if integrated:
        resolved = await db.execute(
            text("SELECT id,resolved_at FROM support_tickets WHERE user_id=:user_id AND resolved_at>=:since ORDER BY resolved_at DESC LIMIT 20")
            .columns(resolved_at=DateTime(timezone=True)),
            {"user_id": user.id, "since": since},
        )
        for ticket_id, resolved_at in resolved:
            add(f"survey:{ticket_id}", "Tu ticket de soporte fue resuelto", "support", resolved_at)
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
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    if await db.get(NoticeRead,(user.id,payload.key)) is None:
        db.add(NoticeRead(user_id=user.id,notice_key=payload.key))
        try:await db.commit()
        except IntegrityError:await db.rollback()
    return {'read':True}


@router.post('/read-all')
async def read_all(db=Depends(get_db), user=Depends(get_current_user)):
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    keys = [item['key'] for item in await feed(db, user) if not item['read']]
    db.add_all([NoticeRead(user_id=user.id, notice_key=key) for key in keys])
    await db.commit()
    return {'marked': len(keys)}
