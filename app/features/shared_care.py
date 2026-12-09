"""Controles y fotos autorizados por membresía, sin URLs públicas."""
from app.features.push import notify_agenda_changed, notify_members, notify_user

import base64
import binascii
import io
import warnings
from datetime import date, datetime, timezone
from uuid import UUID
from typing import Literal
import anyio
from fastapi import APIRouter, Depends, Query, Request, Response, BackgroundTasks
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import undefer
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.core.capabilities import capabilities, require_capability
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.shared_care import CareControl, CirclePhoto, ControlAttachment, PhotoStorageLock
from app.features.moderation_removals import visible
from app.models.user import User
from app.models.photo_reaction import PhotoReaction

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
    kind: Literal['control', 'exam', 'instruction', 'note'] = 'control'


class ControlUpdate(ControlInput):
    version: int = Field(ge=1)


def control_dto(control, *, user=None, membership=None, author=None, editor=None):
    can_edit = user is not None and control.author_id == user.id and membership.role in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR)
    can_delete = user is not None and membership.role in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR) and (
        control.author_id == user.id or membership.role == RoleType.FAMILY and membership.is_owner)
    return {'control_id': control.id, 'control_date': control.control_date,
            'notes': control.notes, 'version': control.version, 'kind': control.kind,
            'author_id': control.author_id, 'author_name': author,
            'edited_at': control.edited_at, 'edited_by': editor,
            'can_edit': can_edit, 'can_delete': can_delete}


async def named_control(db, row, user, membership):
    author = await db.scalar(select(User.full_name).where(User.id == row.author_id)) if row.author_id else None
    editor = await db.scalar(select(User.full_name).where(User.id == row.edited_by_id)) if row.edited_by_id else None
    return control_dto(row, user=user, membership=membership, author=author, editor=editor)


@router.get('/controls')
async def controls(patient_id: UUID, response: Response, page: int = Query(1, ge=1),
                   journal: bool = False, kind: Literal['control','exam','instruction','note'] | None = None,
                   documents: bool = False,
                   db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    from sqlalchemy.orm import aliased
    membership = await member(db, patient_id, user)
    response.headers['Cache-Control'] = 'private, no-store'
    author, editor = aliased(User), aliased(User)
    query = select(CareControl, author.full_name, editor.full_name).outerjoin(author, author.id == CareControl.author_id).outerjoin(editor, editor.id == CareControl.edited_by_id).where(CareControl.patient_id == patient_id)
    if documents:
        if membership.role == RoleType.ELDER:
            raise forbidden()
        query = query.where(
            (CareControl.kind == 'exam') |
            select(ControlAttachment.id).where(
                ControlAttachment.control_id == CareControl.id,
                ControlAttachment.patient_id == patient_id,
                visible('photo', ControlAttachment.id),
            ).exists()
        )
    elif not journal or kind:
        query = query.where(CareControl.kind == (kind if journal else 'control'))
    rows = list(await db.execute(query.order_by(CareControl.control_date.desc(), CareControl.created_at.desc(), CareControl.id.desc()).offset((page-1)*20).limit(21)))
    items = [control_dto(row, user=user, membership=membership, author=name, editor=edited)
             for row, name, edited in rows[:20]]
    if documents and items:
        from app.features.clinical_files import metadata
        by_record = {item['control_id']: [] for item in items}
        files = await db.scalars(select(ControlAttachment).where(
            ControlAttachment.control_id.in_(by_record), ControlAttachment.patient_id == patient_id,
            visible('photo', ControlAttachment.id),
        )
                                 .order_by(ControlAttachment.created_at.desc(), ControlAttachment.id))
        for attachment in files:
            by_record[attachment.control_id].append(metadata(attachment))
        for item in items:
            item['attachments'] = by_record[item['control_id']]
    return {'items': items, **({'document_request_id_supported': True} if documents else {}),
            'has_more': len(rows)>20, 'clinical_log': True,
            'can_edit': membership.role in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR)}


@router.post('/controls', status_code=201, dependencies=[Depends(simple_rate_limit(max_requests=15, window_seconds=60))])
async def create_control(patient_id: UUID, payload: ControlInput, background_tasks: BackgroundTasks,
                         document_request_id: UUID | None = Query(None),
                         db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    editable(membership)
    await db.scalar(select(Patient.id).where(Patient.id == patient_id).with_for_update())
    if document_request_id is not None:
        require_capability(membership, 'clinical_photos.write')
        if payload.kind != 'exam':
            raise AppError(422, 'DOCUMENT_KIND_REQUIRED', 'El identificador se usa para registros de documentos.')
        existing = await db.get(CareControl, document_request_id)
        if existing:
            if (existing.patient_id != patient_id or existing.author_id != user.id or
                    existing.kind != payload.kind or existing.control_date != payload.control_date or
                    existing.notes != payload.notes):
                raise AppError(409, 'DOCUMENT_REQUEST_CHANGED', 'El envío corresponde a otro registro. Actualiza Documentos.')
            return await named_control(db, existing, user, membership)
    count = await db.scalar(select(func.count()).select_from(CareControl).where(CareControl.patient_id == patient_id))
    if count >= 200:
        raise AppError(409, 'CONTROL_LIMIT', 'Este círculo alcanzó el límite de 200 controles. Elimina un registro que ya no necesites.')
    row = CareControl(patient_id=patient_id, author_id=user.id, control_date=payload.control_date, notes=payload.notes, kind=payload.kind)
    if document_request_id is not None:
        row.id = document_request_id
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        if document_request_id is None:
            raise
        await db.rollback()
        raise AppError(409, 'DOCUMENT_REQUEST_CHANGED', 'El envío corresponde a otro registro. Actualiza Documentos.') from None
    await db.refresh(row)
    if row.kind == 'control':
        background_tasks.add_task(notify_agenda_changed, patient_id)
    background_tasks.add_task(notify_members,patient_id,user.id,'controls.read','control',resource_id=row.id)
    return await named_control(db, row, user, membership)


async def locked_control(db, patient_id, control_id, version):
    row = await db.scalar(select(CareControl).where(CareControl.id == control_id, CareControl.patient_id == patient_id).with_for_update())
    if row is None:
        raise not_found()
    if row.version != version:
        raise AppError(409, 'CONTROL_CHANGED', 'Otra persona modificó este control. Actualiza el listado antes de editarlo.')
    return row


@router.patch('/controls/{control_id}')
async def update_control(patient_id: UUID, control_id: UUID, payload: ControlUpdate, background_tasks: BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    editable(membership)
    row = await locked_control(db, patient_id, control_id, payload.version)
    if row.author_id != user.id:
        raise forbidden('Solo puedes editar tus propios registros.')
    was_control = row.kind == 'control'
    # Old APKs do not send kind: preserve a new record's type if they know its ID.
    kind = payload.kind if 'kind' in payload.model_fields_set else row.kind
    row.control_date, row.notes, row.kind, row.version = payload.control_date, payload.notes, kind, row.version+1
    row.edited_by_id, row.edited_at = user.id, datetime.now(timezone.utc)
    await db.commit()
    if was_control or row.kind == 'control':
        background_tasks.add_task(notify_agenda_changed, patient_id)
    background_tasks.add_task(notify_members,patient_id,user.id,'controls.read','control',resource_id=row.id)
    return await named_control(db, row, user, membership)


@router.delete('/controls/{control_id}', status_code=204)
async def delete_control(patient_id: UUID, control_id: UUID, background_tasks: BackgroundTasks, version: int = Query(..., ge=1), db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    editable(membership)
    row = await locked_control(db, patient_id, control_id, version)
    if row.author_id != user.id and not (membership.role == RoleType.FAMILY and membership.is_owner):
        raise forbidden('Solo el autor o el responsable familiar puede borrar este registro.')
    was_control = row.kind == 'control'
    await db.delete(row)
    await db.commit()
    if was_control:
        background_tasks.add_task(notify_agenda_changed, patient_id)


class PhotoInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    caption: str = Field(min_length=1, max_length=200)
    image_base64: str = Field(min_length=4, max_length=2800000)
    category: Literal['general', 'clinical'] = 'general'
    control_id: UUID | None = None


def photo_access(membership, category, *, write=False):
    if category == 'general':
        require_capability(membership, 'photos.write' if write else 'photos.read')
    else:
        require_capability(membership, 'clinical_photos.write' if write else 'clinical_photos.read')


def can_delete_photo(membership, photo, user):
    if membership.role == RoleType.DOCTOR:
        return photo.category == 'clinical' and photo.author_id == user.id
    return membership.role == RoleType.FAMILY and (membership.is_owner or photo.author_id == user.id)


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
async def photos(patient_id: UUID, response: Response, category: Literal['general', 'clinical'] = 'general', db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    photo_access(membership, category)
    response.headers['Cache-Control'] = 'private, no-store'
    rows = list(await db.scalars(select(CirclePhoto).where(CirclePhoto.patient_id == patient_id, CirclePhoto.category == category, visible('photo', CirclePhoto.id)).order_by(CirclePhoto.created_at.desc(), CirclePhoto.id.desc()).limit(20)))
    hearts = dict((await db.execute(select(PhotoReaction.photo_id,func.count()).where(PhotoReaction.photo_id.in_([r.id for r in rows]),PhotoReaction.active.is_(True)).group_by(PhotoReaction.photo_id))).all())
    mine = set(await db.scalars(select(PhotoReaction.photo_id).where(PhotoReaction.photo_id.in_([r.id for r in rows]),PhotoReaction.user_id==user.id,PhotoReaction.active.is_(True))))
    return {'items': [{'photo_id': row.id, 'caption': row.caption, 'created_at': row.created_at,
                       'category': row.category, 'control_id': row.control_id,
                       'heart_count': hearts.get(row.id,0), 'hearted_by_me': row.id in mine,
                       'can_react': category=='general' and membership.role==RoleType.ELDER,
                       'can_delete': can_delete_photo(membership, row, user)} for row in rows],
            'photo_categories': True, 'category': category,
            'can_upload': ('photos.write' if category == 'general' else 'clinical_photos.write') in capabilities(membership)}


class HeartInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    active: bool = Field(strict=True)

@router.put('/photos/{photo_id}/reaction')
async def react_photo(patient_id: UUID,photo_id: UUID,payload: HeartInput,response: Response,db: AsyncSession=Depends(get_db),user: User=Depends(get_current_user)):
    membership=await member(db,patient_id,user)
    if membership.role!=RoleType.ELDER:
        raise forbidden()
    photo=await db.scalar(select(CirclePhoto).where(CirclePhoto.id==photo_id,CirclePhoto.patient_id==patient_id,CirclePhoto.category=='general',visible('photo',CirclePhoto.id)).with_for_update())
    if photo is None:
        raise not_found()
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    insert=sqlite_insert if db.get_bind().dialect.name=='sqlite' else pg_insert
    await db.execute(insert(PhotoReaction).values(photo_id=photo_id,user_id=user.id,active=payload.active).on_conflict_do_update(index_elements=['photo_id','user_id'],set_={'active':payload.active}))
    await db.commit()
    response.headers['Cache-Control']='private, no-store'
    return {'active':payload.active}

@router.post('/photos', status_code=201, dependencies=[Depends(simple_rate_limit(max_requests=4, window_seconds=60))])
async def upload_photo(patient_id: UUID, request: Request, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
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
    photo_access(membership, payload.category, write=True)
    if payload.control_id and payload.category != 'clinical':
        raise AppError(422, 'INVALID_PHOTO_CONTROL', 'Solo una foto clínica puede vincularse a un control.')
    if len(raw)>MAX_PHOTO_BYTES:
        raise AppError(413, 'PHOTO_TOO_LARGE', 'La foto supera los 2 MB. Selecciona una imagen más pequeña.')
    encoded = await anyio.to_thread.run_sync(normalize_photo, raw, limiter=photo_workers)
    lock = await db.scalar(select(PhotoStorageLock).where(PhotoStorageLock.id == 1).with_for_update())
    if lock is None:
        raise AppError(503, 'PHOTO_STORAGE_UNAVAILABLE', 'El almacenamiento de fotos no está listo.')
    if payload.control_id:
        control = await db.scalar(select(CareControl.id).where(CareControl.id == payload.control_id,
            CareControl.patient_id == patient_id).with_for_update())
        if control is None:
            raise not_found()
    total = await db.scalar(select(func.count()).select_from(CirclePhoto))
    # Una foto retirada por moderación no se ve: tampoco ocupa lugar en el círculo.
    count = await db.scalar(select(func.count()).select_from(CirclePhoto).where(CirclePhoto.patient_id == patient_id, CirclePhoto.category == payload.category, visible('photo', CirclePhoto.id)))
    if total>=200:
        raise AppError(409, 'PHOTO_LIMIT', 'Se alcanzó el espacio de fotos del piloto. Elimina una foto antes de añadir otra.')
    if count>=20:
        label = 'recuerdos' if payload.category == 'general' else 'fotografías clínicas'
        raise AppError(409, 'PHOTO_CATEGORY_LIMIT', f'Este círculo alcanzó el límite de 20 {label}. Elimina una foto antes de añadir otra.')
    photo = CirclePhoto(patient_id=patient_id, author_id=user.id, caption=payload.caption, image=encoded,
                        category=payload.category, control_id=payload.control_id)
    db.add(photo)
    await db.commit()
    background_tasks.add_task(notify_members,patient_id,user.id,'photos.read' if payload.category == 'general' else 'clinical_photos.read',
                              'memory' if payload.category == 'general' else 'clinical_photo', resource_id=photo.id)
    return {'photo_id': photo.id}


@router.get('/photos/{photo_id}')
async def view_photo(patient_id: UUID, photo_id: UUID, response: Response, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    row = await db.scalar(select(CirclePhoto).options(undefer(CirclePhoto.image)).where(CirclePhoto.id == photo_id, CirclePhoto.patient_id == patient_id, visible('photo', CirclePhoto.id)))
    if row is None:
        raise not_found()
    photo_access(membership, row.category)
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return {'photo_id': row.id, 'image_base64': base64.b64encode(row.image).decode('ascii'), 'media_type': 'image/jpeg', 'category': row.category, 'control_id': row.control_id}


@router.delete('/photos/{photo_id}', status_code=204)
async def delete_photo(patient_id: UUID, photo_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    membership = await member(db, patient_id, user)
    if membership.role not in (RoleType.FAMILY, RoleType.DOCTOR):
        raise forbidden()
    await db.scalar(select(PhotoStorageLock).where(PhotoStorageLock.id == 1).with_for_update())
    photo = await db.scalar(select(CirclePhoto).where(CirclePhoto.id == photo_id, CirclePhoto.patient_id == patient_id))
    if photo is None:
        raise not_found()
    if not can_delete_photo(membership, photo, user):
        raise forbidden()
    await db.delete(photo)
    await db.commit()
