"""Adjuntos privados del círculo, normalizados y sujetos a cuota del piloto."""
import base64
import binascii
import hashlib
import io
from typing import Literal
from uuid import UUID
import anyio
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import undefer
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, not_found
from app.core.capabilities import require_capability, capabilities
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.features.shared_care import normalize_photo
from app.features.push import notify_members
from app.models.circle import CircleMessage, CircleAttachment
from app.models.shared_care import PhotoStorageLock
from app.features.moderation_removals import visible
from app.models.user import User
router = APIRouter(prefix='/patients/{patient_id}/messages', tags=['chat-attachments'])
workers = anyio.CapacityLimiter(1)
MAX_RAW = 3 * 1024 * 1024

class AttachmentInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    client_id: UUID
    kind: Literal['image', 'audio']
    media_type: str = Field(max_length=80)
    content_base64: str = Field(min_length=4, max_length=4194304)
    text: str = Field(default='', max_length=300)

def normalize_audio(raw):
    import av
    try:
        output = io.BytesIO()
        with av.open(io.BytesIO(raw), mode='r') as source:
            if len(source.streams.audio) != 1 or source.streams.video or source.streams.subtitles:
                raise ValueError()
            stream = source.streams.audio[0]
            if stream.duration and stream.time_base and (float(stream.duration * stream.time_base) > 61):
                raise ValueError()
            with av.open(output, mode='w', format='mp3') as target:
                encoder = target.add_stream('libmp3lame', rate=24000)
                encoder.layout = 'mono'
                encoder.bit_rate = 64000
                resampler = av.AudioResampler(format='s16p', layout='mono', rate=24000)
                samples = 0
                elapsed = 0
                for frame in source.decode(stream):
                    if not frame.sample_rate or frame.sample_rate > 192000 or len(frame.layout.channels) > 8:
                        raise ValueError()
                    elapsed += frame.samples / frame.sample_rate
                    if elapsed > 60:
                        raise ValueError()
                    for converted in resampler.resample(frame):
                        converted.pts = None
                        samples += converted.samples
                        for packet in encoder.encode(converted):
                            target.mux(packet)
                for converted in resampler.resample(None):
                    converted.pts = None
                    samples += converted.samples
                    for packet in encoder.encode(converted):
                        target.mux(packet)
                if samples < 2400:
                    raise ValueError()
                for packet in encoder.encode(None):
                    target.mux(packet)
        result = output.getvalue()
        if len(result) > 600000:
            raise ValueError()
        return (result, round(samples / 24))
    except Exception:
        raise AppError(422, 'INVALID_AUDIO', 'Usa una nota de voz válida de entre 0,1 y 60 segundos, sin video y de hasta 3 MB.') from None

@router.post('/attachments', status_code=201, dependencies=[Depends(simple_rate_limit(max_requests=10, window_seconds=60))])
async def upload(patient_id: UUID, request: Request, background_tasks: BackgroundTasks, db=Depends(get_db), user=Depends(get_current_user)):
    membership = await member(db, patient_id, user, lock=True)
    require_capability(membership, 'chat.write')
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4250000:
            raise AppError(413, 'CHAT_FILE_TOO_LARGE', 'El archivo supera el tamaño permitido.')
        body.extend(chunk)
    try:
        payload = AttachmentInput.model_validate_json(bytes(body))
        raw = base64.b64decode(payload.content_base64, validate=True)
    except (ValidationError, ValueError, binascii.Error):
        raise AppError(422, 'INVALID_CHAT_FILE', 'Revisa el archivo y su formato.') from None
    if not raw or len(raw) > MAX_RAW or (payload.kind == 'image' and len(raw) > 2 * 1024 * 1024):
        raise AppError(413, 'CHAT_FILE_TOO_LARGE', 'Fotos: máximo 2 MB. Audio: máximo 3 MB y 60 segundos.')
    if payload.kind == 'image':
        require_capability(membership, 'photos.read')
        from app.models.enums import RoleType
        if membership.role==RoleType.CAREGIVER:
            from app.features.caregiver_plan import require_feature
            await require_feature(db,user,'family_photos')
    digest = hashlib.sha256(payload.kind.encode() + b'\x00' + payload.text.encode() + b'\x00' + raw).hexdigest()
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    old = await db.scalar(select(CircleMessage).where(CircleMessage.author_id == user.id, CircleMessage.client_id == payload.client_id))
    if old:
        if old.patient_id != patient_id or old.request_hash != digest:
            raise AppError(409, 'MESSAGE_REUSED', 'Este envío ya corresponde a otro contenido.')
        return {'message_id': old.id, 'existing': True}
    if payload.kind == 'image':
        if payload.media_type not in ('image/jpeg', 'image/png', 'image/webp'):
            raise AppError(422, 'INVALID_PHOTO', 'Usa JPEG, PNG o WebP.')
        content = await anyio.to_thread.run_sync(normalize_photo, raw, limiter=workers)
        mime = 'image/jpeg'
        duration = None
    else:
        if payload.media_type.split(';')[0] not in ('audio/webm', 'audio/ogg', 'audio/mp4', 'audio/mpeg', 'audio/wav', 'audio/x-wav'):
            raise AppError(422, 'INVALID_AUDIO', 'Este formato de audio no está admitido.')
        content, duration = await anyio.to_thread.run_sync(normalize_audio, raw, limiter=workers)
        mime = 'audio/mpeg'
    lock = await db.scalar(select(PhotoStorageLock.id).where(PhotoStorageLock.id == 1).with_for_update())
    if lock is None:
        raise AppError(503, 'CHAT_STORAGE_UNAVAILABLE', 'El almacenamiento aún no está listo.')
    total = await db.scalar(select(func.coalesce(func.sum(CircleAttachment.size_bytes), 0)))
    own, count = (await db.execute(select(func.coalesce(func.sum(CircleAttachment.size_bytes), 0), func.count()).where(CircleAttachment.patient_id == patient_id))).one()
    if total + len(content) > 50 * 1024 * 1024 or own + len(content) > 15 * 1024 * 1024 or count >= 100:
        raise AppError(409, 'CHAT_STORAGE_LIMIT', 'El círculo alcanzó la cuota de adjuntos del piloto. Puedes seguir usando texto.')
    message = CircleMessage(patient_id=patient_id, author_id=user.id, author_role=membership.role, text=payload.text, client_id=payload.client_id, request_hash=digest)
    db.add(message)
    await db.flush()
    db.add(CircleAttachment(message_id=message.id, patient_id=patient_id, kind=payload.kind, media_type=mime, size_bytes=len(content), duration_ms=duration, content=content))
    await db.commit()
    background_tasks.add_task(notify_members, patient_id, user.id, 'chat.read')
    return {'message_id': message.id, 'existing': False}

@router.get('/attachments/{message_id}')
async def read(patient_id: UUID, message_id: UUID, response: Response, db=Depends(get_db), user=Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    require_capability(membership, 'chat.read')
    row = await db.scalar(select(CircleAttachment).options(undefer(CircleAttachment.content)).where(CircleAttachment.message_id == message_id, CircleAttachment.patient_id == patient_id, visible('chat_message', CircleAttachment.message_id)))
    if row is None:
        raise not_found()
    if row.kind == 'image':
        require_capability(membership, 'photos.read')
    response.headers['Cache-Control'] = 'private, no-store'
    return {'content_base64': base64.b64encode(row.content).decode(), 'media_type': row.media_type}
