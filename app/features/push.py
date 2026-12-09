"""Push opt-in: destinos de proveedores conocidos y contenido genérico en pantalla bloqueada."""
import base64
import hashlib
import hmac
import json
import logging
from functools import partial
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID
from datetime import datetime, timezone
import anyio
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError
from app.api.deps import get_current_user
from app.core.database import get_db, AsyncSessionLocal
from app.core.config import get_settings
from app.core.exceptions import AppError, unauthorized
from app.core.security import decode_payload, TokenType, TokenPayloadError
from app.core.rate_limit import simple_rate_limit
from app.core.capabilities import MEDICATION_REMINDER_ROLES, capabilities
from app.models.product import PushSubscription, RefreshSession
from app.models.patient_member import PatientMember
from app.models.user import User
from app.models.patient import Patient
from app.models.enums import RoleType
from app.models.mobile_notices import DeviceToken
from app.features.fcm import AGENDA_CHANGED, active_sessions, deliver_mobile, get_sender
from app.features.moderation_removals import is_removed, visible
from app.models.circle import CircleAttachment, CircleMessage
from app.models.marketplace import CareInquiry
from app.models.routine import RoutineActivity
from app.features.push_copy import actor_name, chat_preview, copy
from app.models.shared_care import CareControl, CirclePhoto, ControlAttachment

router=APIRouter(prefix='/notifications/push',tags=['push'])
logger=logging.getLogger('agecare.push')
workers=anyio.CapacityLimiter(2)


class Keys(BaseModel):
    model_config=ConfigDict(extra='forbid')
    p256dh:str=Field(min_length=80,max_length=128,pattern=r'^[A-Za-z0-9_-]+=*$')
    auth:str=Field(min_length=20,max_length=64,pattern=r'^[A-Za-z0-9_-]+=*$')

    @field_validator('p256dh','auth')
    @classmethod
    def valid_key(cls,value,info):
        try:
            decoded=base64.urlsafe_b64decode(value+'='*((-len(value))%4))
            if len(decoded)!=(65 if info.field_name=='p256dh' else 16):
                raise ValueError()
        except Exception:
            raise ValueError('Clave push inválida') from None
        return value


class Subscription(BaseModel):
    model_config=ConfigDict(extra='forbid')
    endpoint:str=Field(min_length=10,max_length=2048)
    keys:Keys
    expirationTime:int|None=None

    @field_validator('endpoint')
    @classmethod
    def known_provider(cls,value):
        url=urlsplit(value)
        host=(url.hostname or '').lower()
        allowed=host in {'fcm.googleapis.com','updates.push.services.mozilla.com','web.push.apple.com'} or host.endswith('.notify.windows.com')
        if url.scheme!='https' or not allowed or url.username or url.password or url.fragment or url.port not in (None,443):
            raise ValueError('Proveedor push no admitido')
        return value


def _web_can_send(settings):
    return (
        settings.push_enabled
        and bool(settings.push_private_key.get_secret_value())
        and bool(settings.push_subject.strip())
    )


@router.get('/config')
async def config(response:Response, agenda_sync: bool = False, help_alerts: bool = False,
                 db=Depends(get_db), user=Depends(get_current_user)):
    settings=get_settings();response.headers['Cache-Control']='private, no-store'
    result = {'enabled':_web_can_send(settings) and bool(settings.push_public_key),'public_key':settings.push_public_key,'mobile_enabled':get_sender() is not None, **({'agenda_sync': True} if agenda_sync else {})}
    if help_alerts:
        from app.features.help_alerts import help_receiver_filter
        allowed = await db.scalar(select(PatientMember.id).join(Patient).where(
            PatientMember.user_id == user.id, Patient.archived_at.is_(None), help_receiver_filter(),
        ).limit(1))
        result.update(help_ring=True, help_eligible=allowed is not None)
    return result


class DeviceRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=16, max_length=4096, pattern=r"^[A-Za-z0-9_:.\-]+$", repr=False)
    platform: Literal["android"]
    agenda_sync: bool = False
    help_ring: bool = False


async def _lock_mobile_session(db, request, user_id):
    try:
        claims = decode_payload(request.headers.get("authorization", "").removeprefix("Bearer "), TokenType.ACCESS)
        family = UUID(claims["sid"])
    except (TokenPayloadError, KeyError, ValueError):
        raise unauthorized("Vuelve a iniciar sesión para administrar los avisos.") from None
    await db.scalar(select(User.id).where(User.id == user_id).with_for_update())
    active = await db.scalar(select(RefreshSession.id).where(
        RefreshSession.family_id == family, RefreshSession.user_id == user_id,
        *active_sessions(datetime.now(timezone.utc)),
    ).limit(1).with_for_update())
    if active is None:
        raise unauthorized("Vuelve a iniciar sesión para administrar los avisos.")
    return family


@router.post("/devices", dependencies=[Depends(simple_rate_limit(max_requests=15, window_seconds=60))])
async def register_device(payload: DeviceRegistration, request: Request, db=Depends(get_db), user=Depends(get_current_user)):
    if get_sender() is None:
        raise AppError(503, "MOBILE_PUSH_NOT_CONFIGURED", "Los avisos del teléfono todavía no están habilitados.")
    digest = hashlib.sha256(payload.token.encode()).hexdigest()
    user_id = user.id
    for attempt in range(2):
        family = await _lock_mobile_session(db, request, user_id)
        row = await db.scalar(select(DeviceToken).where(DeviceToken.token_hash == digest).with_for_update())
        if row is None or row.user_id != user_id:
            old_devices = list(await db.scalars(select(DeviceToken.id).where(
                DeviceToken.user_id == user_id,
            ).order_by(DeviceToken.updated_at.desc(), DeviceToken.id.desc()).offset(4)))
            if old_devices:
                await db.execute(delete(DeviceToken).where(DeviceToken.id.in_(old_devices)))
        if row is None:
            row = DeviceToken(token_hash=digest)
            db.add(row)
        row.user_id = user_id
        row.family_id = family
        row.platform = payload.platform
        row.agenda_sync = payload.agenda_sync
        row.help_ring = payload.help_ring
        row.token = payload.token
        row.updated_at = datetime.now(timezone.utc)
        try:
            await db.commit()
            return {"registered": True}
        except IntegrityError:
            await db.rollback()
            if attempt:
                raise AppError(409, "DEVICE_REGISTRATION_CHANGED", "El registro cambió. Intenta nuevamente.") from None


@router.delete("/devices", status_code=204)
async def unregister_device(request: Request, db=Depends(get_db), user=Depends(get_current_user)):
    family = await _lock_mobile_session(db, request, user.id)
    await db.execute(delete(DeviceToken).where(
        DeviceToken.user_id == user.id, DeviceToken.family_id == family,
    ))
    await db.commit()


@router.post('/subscriptions',dependencies=[Depends(simple_rate_limit(max_requests=5,window_seconds=60))])
async def subscribe(payload:Subscription,request:Request,db=Depends(get_db),user=Depends(get_current_user)):
    settings=get_settings()
    if not _web_can_send(settings):
        raise AppError(503,'PUSH_NOT_CONFIGURED','Los avisos del dispositivo todavía no están habilitados.')
    try:
        claims=decode_payload(request.headers.get('authorization','').removeprefix('Bearer '),TokenType.ACCESS)
        family=UUID(claims['sid'])
    except (TokenPayloadError,KeyError,ValueError):
        raise unauthorized('Vuelve a iniciar sesión antes de activar los avisos.') from None
    await db.scalar(select(User.id).where(User.id==user.id).with_for_update())
    await db.scalar(select(RefreshSession.id).where(RefreshSession.family_id==family).limit(1).with_for_update())
    count=len(list(await db.scalars(select(PushSubscription.id).where(PushSubscription.user_id==user.id))))
    digest=hashlib.sha256(payload.endpoint.encode()).hexdigest()
    row=await db.scalar(select(PushSubscription).where(PushSubscription.endpoint_hash==digest).with_for_update())
    if row is not None and row.user_id!=user.id and (not hmac.compare_digest(row.p256dh,payload.keys.p256dh) or not hmac.compare_digest(row.auth,payload.keys.auth)):
        raise AppError(409,'PUSH_SUBSCRIPTION_MISMATCH','La suscripción no corresponde a este dispositivo.')
    if row is None:
        if count>=5:
            raise AppError(409,'PUSH_DEVICE_LIMIT','Esta cuenta tiene cinco dispositivos. Desactiva uno antes de añadir otro.')
        row=PushSubscription(endpoint_hash=digest);db.add(row)
    row.user_id,row.family_id=user.id,family
    row.endpoint,row.p256dh,row.auth=payload.endpoint,payload.keys.p256dh,payload.keys.auth
    await db.commit()
    return {'subscribed':True}


@router.delete('/subscriptions',status_code=204)
async def unsubscribe(request:Request,db=Depends(get_db),user=Depends(get_current_user)):
    claims=decode_payload(request.headers.get('authorization','').removeprefix('Bearer '),TokenType.ACCESS)
    if claims.get('sid'):
        await db.execute(delete(PushSubscription).where(PushSubscription.user_id==user.id,PushSubscription.family_id==UUID(claims['sid'])))
        await db.commit()


def deliver(row):
    import requests
    from pywebpush import webpush
    class NoRedirects(requests.Session):
        def request(self,*args,**kwargs):
            kwargs['allow_redirects']=False
            return super().request(*args,**kwargs)
    settings=get_settings()
    with NoRedirects() as client:
        client.trust_env=False
        return webpush({'endpoint':row.endpoint,'keys':{'p256dh':row.p256dh,'auth':row.auth}},
            data=json.dumps({'title':'AgeCare','body':'Tienes novedades en tu círculo. Abre AgeCare para consultarlas.'}),
            vapid_private_key=settings.push_private_key.get_secret_value(),vapid_claims={'sub':settings.push_subject},
            ttl=3600,timeout=5,requests_session=client)


async def _notify_web(user_id):
    if not _web_can_send(get_settings()):
        return
    try:
        async with AsyncSessionLocal() as db:
            active=select(RefreshSession.family_id).where(RefreshSession.user_id==user_id,RefreshSession.used_at.is_(None),RefreshSession.revoked_at.is_(None),RefreshSession.expires_at>datetime.now(timezone.utc))
            rows=list(await db.scalars(select(PushSubscription).where(PushSubscription.user_id==user_id,PushSubscription.family_id.in_(active)).limit(5)))
            for row in rows:
                try:
                    response=await anyio.to_thread.run_sync(partial(deliver,row),limiter=workers)
                    if getattr(response,'status_code',200)>=400:
                        logger.warning('push_delivery_rejected')
                except Exception as error:
                    response=getattr(error,'response',None)
                    status=getattr(response,'status_code',None)
                    if status in (404,410):
                        await db.delete(row);await db.commit()
                    logger.warning('push_delivery_failed status=%s',status or 'transport')
    except Exception:
        logger.warning('push_background_unavailable')


async def notify_user(user_id, category="update", *, inquiry_id=None, actor_id=None):
    if get_sender() is not None:
        try:
            async with AsyncSessionLocal() as db:
                if category == 'inquiry' and inquiry_id is not None:
                    inquiry = await db.get(CareInquiry, inquiry_id)
                    participants = {inquiry.family_id, inquiry.caregiver_id} if inquiry else set()
                    if user_id == actor_id or participants != {user_id, actor_id}:
                        return
                    allowed = await db.scalar(select(User.id).where(
                        User.id == user_id, User.profile_role.in_((RoleType.FAMILY, RoleType.CAREGIVER)),
                    ))
                    if allowed is None or await is_removed(db, 'caregiver_profile', inquiry.caregiver_id):
                        return
                    title = await actor_name(db, actor_id)
                    preview = copy(title, 'Actualizó una consulta del Marketplace.')
                    await deliver_mobile(db, [user_id], category, payload_for=lambda _: preview)
                else:
                    await deliver_mobile(db, [user_id], category)
                await db.commit()
        except Exception:
            logger.warning("fcm_background_unavailable")
    await _notify_web(user_id)


_PUSH_CAPABILITY = {
    'chat': 'chat.read', 'memory': 'photos.read',
    'clinical_photo': 'clinical_photos.read', 'document': 'controls.read',
    'control': 'controls.read', 'routine': 'routine.read',
    'activity_done': 'routine.read',
    'dose': 'dose_alerts.read', 'vital': 'dose_alerts.read', 'fall': 'dose_alerts.read',
}
_PUSH_RESOURCE = {
    'chat': (CircleMessage, 'chat_message'),
    'memory': (CirclePhoto, 'photo'),
    'clinical_photo': (CirclePhoto, 'photo'),
    'document': (ControlAttachment, 'photo'),
    'control': (CareControl, None),
    'routine': (RoutineActivity, None),
    'activity_done': (RoutineActivity, None),
}
_PUSH_ACTION = {
    'memory': 'Subió una foto a Recuerdos de',
    'clinical_photo': 'Subió una foto clínica de',
    'document': 'Agregó un documento de salud de',
    'control': 'Actualizó la bitácora de',
    'routine': 'Actualizó la rutina de',
    'activity_done': 'Marcó una actividad como realizada para',
    'dose': 'Hay una toma pendiente de confirmar de',
    'vital': 'Hay un aviso de signo fuera de rango de',
    'fall': 'Hay un aviso de caída de',
}


async def _circle_preview(db, patient, category, resource, actor_id):
    if category == 'chat' and resource is not None:
        title = 'Asistente de AgeCare' if resource.is_assistant else await actor_name(
            db, resource.author_id, resource.author_role)
        attachment = await db.scalar(select(CircleAttachment.kind).where(
            CircleAttachment.message_id == resource.id))
        body = {'audio': 'Envió un mensaje de voz.', 'image': 'Envió una foto.'}.get(attachment)
        if body is None:
            body = ('Respondió en el chat.' if resource.is_assistant
                    else chat_preview(resource.text))
        group = 'chat-' + hashlib.sha256(patient.id.bytes).hexdigest()[:24]
        return copy(title, body, group=group)
    if category not in _PUSH_ACTION:
        return None
    role = await db.scalar(select(PatientMember.role).where(
        PatientMember.patient_id == patient.id, PatientMember.user_id == actor_id,
    )) if actor_id is not None else None
    title = await actor_name(db, actor_id, role) if actor_id is not None else 'AgeCare'
    return copy(title, f'{_PUSH_ACTION[category]} {patient.full_name}.')


async def notify_members(patient_id, exclude_user_id, capability, category="update", *, resource_id=None):
    if not _web_can_send(get_settings()) and get_sender() is None:
        return
    try:
        async with AsyncSessionLocal() as db:
            patient = await db.scalar(select(Patient).where(
                Patient.id == patient_id, Patient.archived_at.is_(None)))
            if patient is None:
                return
            resource = None
            if resource_id is not None and category in _PUSH_RESOURCE:
                model, moderation_type = _PUSH_RESOURCE[category]
                query = select(model).where(model.id == resource_id, model.patient_id == patient_id)
                if moderation_type:
                    query = query.where(visible(moderation_type, model.id))
                resource = await db.scalar(query)
                if resource is None:
                    return
            rows = await db.scalars(select(PatientMember).where(
                PatientMember.patient_id == patient_id,
                PatientMember.user_id != exclude_user_id,
            ).limit(100))
            required = _PUSH_CAPABILITY.get(category, capability)
            members = [row for row in rows if {capability, required}.issubset(capabilities(row))]
            ids = [row.user_id for row in members]
            if get_sender() is not None:
                try:
                    mobile_ids = [row.user_id for row in members if category != 'activity_done'
                                  or row.role in (RoleType.FAMILY, RoleType.CAREGIVER)]
                    preview = await _circle_preview(db, patient, category, resource, exclude_user_id)
                    if preview:
                        await deliver_mobile(db, mobile_ids, category, payload_for=lambda _: preview)
                    else:
                        await deliver_mobile(db, mobile_ids, category)
                    await db.commit()
                except Exception:
                    logger.warning('fcm_circle_unavailable')
        for user_id in ids:
            await _notify_web(user_id)
    except Exception:
        logger.warning('push_circle_unavailable')


async def notify_agenda_changed(patient_id, *, medications=False):
    if get_sender() is None:
        return
    try:
        async with AsyncSessionLocal() as db:
            members = await db.scalars(select(PatientMember).join(Patient).where(
                Patient.archived_at.is_(None), PatientMember.patient_id == patient_id,
                PatientMember.role.in_(MEDICATION_REMINDER_ROLES if medications else (
                    RoleType.ELDER, RoleType.FAMILY, RoleType.CAREGIVER,
                )),
            ))
            ids = [row.user_id for row in members if medications or 'routine.read' in capabilities(row)]
            await deliver_mobile(db, ids, AGENDA_CHANGED)
            await db.commit()
    except Exception:
        logger.warning('fcm_agenda_unavailable')
