"""Controles y fotos autorizados por membresía, sin URLs públicas."""
from app.features.push import notify_members, notify_user

import base64
import binascii
import io
import warnings
from datetime import date
from uuid import UUID
import anyio
from fastapi import APIRouter, Depends, Query, Request, Response, BackgroundTasks
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import undefer
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.core.capabilities import require_capability
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.shared_care import CareControl, CirclePhoto, PhotoStorageLock
from app.models.user import User

router = APIRouter(prefix='/patients/{patient_id}', tags=['shared-care'])
photo_workers = anyio.CapacityLimiter(2)
MAX_PHOTO_BYTES = 2 * 1024 * 1024
MAX_BODY_BYTES = 3 * 1024 * 1024
MAX_STORED_BYTES = 512 * 1024


def editable(membership):
    if membership.role not in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR):
        raise forbidden()


class ControlInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    control_date: date
    notes: str = Field(min_length=1, max_length=1200)


class ControlUpdate(ControlInput):
    version: int = Field(ge=1)


def control_dto(control):
    return {'control_id': control.id, 'control_date': control.control_date,
            'notes': control.notes, 'version': control.version}


@router.get('/controls')
async def controls(patient_id: UUID, response: Response, page: int = Query(1, ge=1), db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    response.headers['Cache-Control'] = 'private, no-store'
    rows = await db.scalars(select(CareControl).where(CareControl.patient_id == patient_id).order_by(CareControl.control_date, CareControl.id).offset((page-1)*20).limit(21))
    items = list(rows)
    return {'items': [control_dto(row) for row in items[:20]], 'has_more': len(items)>20,
            'can_edit': membership.role in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR)}


@router.post('/controls', status_code=201, dependencies=[Depends(simple_rate_limit(max_requests=15, window_seconds=60))])
async def create_control(patient_id: UUID, payload: ControlInput, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    editable(await member(db, patient_id, user))
    await db.scalar(select(Patient.id).where(Patient.id == patient_id).with_for_update())
    count = await db.scalar(select(func.count()).select_from(CareControl).where(CareControl.patient_id == patient_id))
    if count >= 200:
        raise AppError(409, 'CONTROL_LIMIT', 'Este círculo alcanzó el límite de 200 controles. Elimina un registro que ya no necesites.')
    row = CareControl(patient_id=patient_id, author_id=user.id, control_date=payload.control_date, notes=payload.notes)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    background_tasks.add_task(notify_members,patient_id,user.id,'controls.write')
    return control_dto(row)


async def locked_control(db, patient_id, control_id, version):
    row = await db.scalar(select(CareControl).where(CareControl.id == control_id, CareControl.patient_id == patient_id).with_for_update())
    if row is None:
        raise not_found()
    if row.version != version:
        raise AppError(409, 'CONTROL_CHANGED', 'Otra persona modificó este control. Actualiza el listado antes de editarlo.')
    return row


@router.patch('/controls/{control_id}')
async def update_control(patient_id: UUID, control_id: UUID, payload: ControlUpdate, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    editable(await member(db, patient_id, user))
    row = await locked_control(db, patient_id, control_id, payload.version)
    row.control_date, row.notes, row.version = payload.control_date, payload.notes, row.version+1
    await db.commit()
    background_tasks.add_task(notify_members,patient_id,user.id,'controls.write')
    return control_dto(row)


@router.delete('/controls/{control_id}', status_code=204)
async def delete_control(patient_id: UUID, control_id: UUID, version: int = Query(..., ge=1), db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    editable(await member(db, patient_id, user))
    row = await locked_control(db, patient_id, control_id, version)
    await db.delete(row)
    await db.commit()


class PhotoInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    caption: str = Field(min_length=1, max_length=200)
    image_base64: str = Field(min_length=4, max_length=2800000)


def normalize_photo(raw: bytes) -> bytes:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP']) as check:
                if check.width * check.height > 12000000 or getattr(check, 'n_frames', 1) != 1:
                    raise ValueError('dimensions')
                check.verify()
            with Image.open(io.BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP']) as source:
                image = ImageOps.exif_transpose(source).convert('RGB')
                image.thumbnail((1200, 1200))
                image.info.clear()
                for edge in (1200, 900, 640):
                    image.thumbnail((edge, edge))
                    output = io.BytesIO()
                    image.save(output, format='JPEG', quality=78)
                    if output.tell() <= MAX_STORED_BYTES:
                        return output.getvalue()
                raise ValueError('encoded_size')
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise AppError(422, 'INVALID_PHOTO', 'Usa una foto JPEG, PNG o WebP estática de hasta 12 megapíxeles.')


@router.get('/photos')
async def photos(patient_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    require_capability(membership, 'photos.read')
    response.headers['Cache-Control'] = 'private, no-store'
    rows = await db.scalars(select(CirclePhoto).where(CirclePhoto.patient_id == patient_id).order_by(CirclePhoto.created_at.desc(), CirclePhoto.id.desc()).limit(20))
    return {'items': [{'photo_id': row.id, 'caption': row.caption, 'created_at': row.created_at,
                       'can_delete': membership.role == RoleType.FAMILY and (membership.is_owner or row.author_id == user.id)} for row in rows],
            'can_upload': membership.role in (RoleType.FAMILY, RoleType.CAREGIVER)}


@router.post('/photos', status_code=201, dependencies=[Depends(simple_rate_limit(max_requests=4, window_seconds=60))])
async def upload_photo(patient_id: UUID, request: Request, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    require_capability(membership, 'photos.write')
    body = bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>MAX_BODY_BYTES:
            raise AppError(413, 'PHOTO_TOO_LARGE', 'La foto supera el límite de carga.')
        body.extend(chunk)
    try:
        payload = PhotoInput.model_validate_json(bytes(body))
        raw = base64.b64decode(payload.image_base64, validate=True)
    except (ValidationError, binascii.Error, ValueError):
        raise AppError(422, 'INVALID_PHOTO', 'Revisa la descripción y el formato de la foto.')
    if len(raw)>MAX_PHOTO_BYTES:
        raise AppError(413, 'PHOTO_TOO_LARGE', 'La foto supera los 2 MB. Selecciona una imagen más pequeña.')
    encoded = await anyio.to_thread.run_sync(normalize_photo, raw, limiter=photo_workers)
    lock = await db.scalar(select(PhotoStorageLock).where(PhotoStorageLock.id == 1).with_for_update())
    if lock is None:
        raise AppError(503, 'PHOTO_STORAGE_UNAVAILABLE', 'El almacenamiento de fotos no está listo.')
    total = await db.scalar(select(func.count()).select_from(CirclePhoto))
    count = await db.scalar(select(func.count()).select_from(CirclePhoto).where(CirclePhoto.patient_id == patient_id))
    if total>=200 or count>=20:
        raise AppError(409, 'PHOTO_LIMIT', 'Se alcanzó el espacio de fotos del piloto. Elimina una foto antes de añadir otra.')
    photo = CirclePhoto(patient_id=patient_id, author_id=user.id, caption=payload.caption, image=encoded)
    db.add(photo)
    await db.commit()
    background_tasks.add_task(notify_members,patient_id,user.id,'photos.read')
    return {'photo_id': photo.id}


@router.get('/photos/{photo_id}')
async def view_photo(patient_id: UUID, photo_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    require_capability(await member(db, patient_id, user), 'photos.read')
    row = await db.scalar(select(CirclePhoto).options(undefer(CirclePhoto.image)).where(CirclePhoto.id == photo_id, CirclePhoto.patient_id == patient_id))
    if row is None:
        raise not_found()
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return {'photo_id': row.id, 'image_base64': base64.b64encode(row.image).decode('ascii'), 'media_type': 'image/jpeg'}


@router.delete('/photos/{photo_id}', status_code=204)
async def delete_photo(patient_id: UUID, photo_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    if membership.role != RoleType.FAMILY:
        raise forbidden()
    await db.scalar(select(PhotoStorageLock).where(PhotoStorageLock.id == 1).with_for_update())
    photo = await db.scalar(select(CirclePhoto).where(CirclePhoto.id == photo_id, CirclePhoto.patient_id == patient_id))
    if photo is None:
        raise not_found()
    if not membership.is_owner and photo.author_id != user.id:
        raise forbidden()
    await db.delete(photo)
    await db.commit()
