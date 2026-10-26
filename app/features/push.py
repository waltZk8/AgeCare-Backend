"""Push opt-in: destinos de proveedores conocidos y contenido genérico en pantalla bloqueada."""
import base64
import hashlib
import hmac
import json
import logging
from functools import partial
from urllib.parse import urlsplit
from uuid import UUID
from datetime import datetime, timezone
import anyio
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, delete
from app.api.deps import get_current_user
from app.core.database import get_db, AsyncSessionLocal
from app.core.config import get_settings
from app.core.exceptions import AppError, unauthorized
from app.core.security import decode_payload, TokenType, TokenPayloadError
from app.core.rate_limit import simple_rate_limit
from app.core.capabilities import capabilities
from app.models.product import PushSubscription, RefreshSession
from app.models.patient_member import PatientMember
from app.models.user import User
from app.models.patient import Patient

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


@router.get('/config')
async def config(response:Response,user=Depends(get_current_user)):
    settings=get_settings();response.headers['Cache-Control']='private, no-store'
    return {'enabled':settings.push_enabled and bool(settings.push_public_key) and bool(settings.push_private_key.get_secret_value()),'public_key':settings.push_public_key}


@router.post('/subscriptions',dependencies=[Depends(simple_rate_limit(max_requests=5,window_seconds=60))])
async def subscribe(payload:Subscription,request:Request,db=Depends(get_db),user=Depends(get_current_user)):
    settings=get_settings()
    if not settings.push_enabled or not settings.push_private_key.get_secret_value():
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


async def notify_user(user_id):
    if not get_settings().push_enabled:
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


async def notify_members(patient_id,exclude_user_id,capability):
    if not get_settings().push_enabled:
        return
    try:
        async with AsyncSessionLocal() as db:
            rows=await db.scalars(select(PatientMember).join(Patient,Patient.id==PatientMember.patient_id).where(Patient.archived_at.is_(None),PatientMember.patient_id==patient_id,PatientMember.user_id!=exclude_user_id).limit(100))
            ids=[r.user_id for r in rows if capability in capabilities(r)]
        for user_id in ids:
            await notify_user(user_id)
    except Exception:
        logger.warning('push_circle_unavailable')
