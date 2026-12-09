"""Marketplace autenticado, sin concesión de membresías clínicas."""
from app.features.push import notify_members, notify_user

from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response, BackgroundTasks
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit
from app.models.enums import RoleType
from app.models.user import User
from app.models.marketplace import CaregiverListing, CareInquiry, InquiryMessage
from app.models.product import ProfessionalAsset
from app.features.moderation_removals import is_removed, visible
from app.integrations.console_client import configured
from app.integrations.console_outbound import send_caregiver
from app.models.console_feed import ConsoleFeedItem


async def market_user(response: Response, user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    if user.profile_role not in (RoleType.FAMILY, RoleType.CAREGIVER):
        raise forbidden()
    return user


def confirmed(user):
    if not user.email_verified:
        raise AppError(403, 'EMAIL_NOT_VERIFIED', 'Confirma tu correo en Mi cuenta para publicar o enviar una consulta.')


router = APIRouter(prefix='/marketplace', tags=['marketplace'])


class ListingInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    display_name: str = Field(min_length=2, max_length=80)
    commune: str = Field(min_length=2, max_length=80)
    introduction: str = Field(min_length=10, max_length=1200)
    services: str = Field(min_length=2, max_length=400)
    availability: str = Field(min_length=2, max_length=200)
    years_experience: int = Field(ge=0, le=60)
    published: bool = False
    version: int = Field(ge=0)


async def family_visible(db, caregiver_column):
    """Condiciones para que una familia vea a una cuidadora."""
    conditions = [visible('caregiver_profile', caregiver_column)]
    if configured():
        # Con la consola conectada solo se muestran los perfiles que aprobó.
        found = await db.scalars(select(ConsoleFeedItem.item_id).where(
            ConsoleFeedItem.feed == 'caregivers', ConsoleFeedItem.status == 'approved'))
        approved = []
        for value in found:
            try:
                approved.append(UUID(value))
            except ValueError:
                continue
        conditions.append(caregiver_column.in_(approved))
    return conditions


async def review_status(db, row):
    if await is_removed(db, 'caregiver_profile', row.user_id):
        return 'removed'
    if not configured() or not row.published:
        return None
    found = await db.get(ConsoleFeedItem, ('caregivers', str(row.user_id)))
    return found.status if found else 'pending'


def listing_dto(row, own=False):
    data = {field: getattr(row, field) for field in ('display_name', 'commune', 'introduction', 'services', 'availability', 'years_experience')}
    data['caregiver_id'] = row.user_id
    if own:
        data.update(published=row.published, version=row.version)
    return data


@router.get('/profile')
async def own_profile(db: AsyncSession = Depends(get_db), user: User = Depends(market_user)):
    if user.profile_role != RoleType.CAREGIVER:
        raise forbidden()
    row = await db.get(CaregiverListing, user.id)
    if row is None:
        return {'profile': None}
    return {'profile': {**listing_dto(row, True), 'review_status': await review_status(db, row)}}


@router.put('/profile', dependencies=[Depends(simple_rate_limit(max_requests=10, window_seconds=60))])
async def save_profile(payload: ListingInput, background_tasks: BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(market_user)):
    if user.profile_role != RoleType.CAREGIVER:
        raise forbidden()
    if payload.published:
        confirmed(user)
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    row = await db.scalar(select(CaregiverListing).where(CaregiverListing.user_id == user.id).with_for_update())
    if payload.version != (row.version if row else 0):
        raise AppError(409, 'PROFILE_CHANGED', 'El perfil cambió. Actualiza antes de volver a guardarlo.')
    if row is None:
        row = CaregiverListing(user_id=user.id, version=0)
        db.add(row)
    for key, value in payload.model_dump(exclude={'version'}).items():
        setattr(row, key, value)
    row.version += 1
    await db.commit()
    if row.published and configured():
        background_tasks.add_task(send_caregiver, user.id)
    return {'profile': {**listing_dto(row, True), 'review_status': await review_status(db, row)}}


@router.get('/caregivers')
async def catalog(q: str = Query('', max_length=80), page: int = Query(1, ge=1), db: AsyncSession = Depends(get_db), user: User = Depends(market_user)):
    if user.profile_role != RoleType.FAMILY:
        raise forbidden()
    query = select(CaregiverListing).join(User, User.id == CaregiverListing.user_id).where(CaregiverListing.published.is_(True), User.email_verified.is_(True), User.profile_role == RoleType.CAREGIVER)
    query = query.where(*await family_visible(db, CaregiverListing.user_id))
    if q.strip():
        query = query.where(or_(func.lower(CaregiverListing.commune).contains(q.strip().lower(), autoescape=True), func.lower(CaregiverListing.services).contains(q.strip().lower(), autoescape=True)))
    from app.features.caregiver_plan import featured_expression
    rows = list(await db.scalars(query.order_by(featured_expression(CaregiverListing.user_id).desc(),CaregiverListing.display_name, CaregiverListing.user_id).offset((page-1)*20).limit(21)))
    ids=[row.user_id for row in rows[:20]]
    assets=await db.execute(select(ProfessionalAsset.user_id,ProfessionalAsset.kind).where(ProfessionalAsset.user_id.in_(ids),ProfessionalAsset.share_with_families.is_(True))) if ids else []
    visible=set(assets.all()) if ids else set()
    prior=list(await db.scalars(select(CareInquiry).where(CareInquiry.family_id==user.id,CareInquiry.caregiver_id.in_(ids)))) if ids else []
    conversations={r.caregiver_id:inquiry_dto(r) for r in prior}
    from app.features.caregiver_reviews import review_summaries
    summaries = await review_summaries(db, ids)
    featured_ids=set(await db.scalars(select(CaregiverListing.user_id).where(CaregiverListing.user_id.in_(ids),featured_expression(CaregiverListing.user_id))))
    return {'items': [{**listing_dto(row), **summaries.get(row.user_id, {'review_count': 0, 'rating_average': None}), 'featured':row.user_id in featured_ids,'has_avatar':(row.user_id,'avatar') in visible,'has_certificate':(row.user_id,'certificate') in visible,'verification_status':'not_verified','existing_inquiry':conversations.get(row.user_id)} for row in rows[:20]], 'has_more': len(rows)>20}


class MessageInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=2000)
    client_id: UUID


class StartInput(MessageInput):
    caregiver_id: UUID


class StateInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['accepted', 'discarded', 'pending']
    version: int = Field(ge=1)


def inquiry_dto(row):
    return {'inquiry_id': row.id, 'status': row.status, 'version': row.version, 'created_at': row.created_at}


async def participant(db, inquiry_id, user, lock=False):
    query = select(CareInquiry).where(CareInquiry.id == inquiry_id, or_(CareInquiry.family_id == user.id, CareInquiry.caregiver_id == user.id))
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise not_found()
    return row


@router.post('/inquiries', dependencies=[Depends(simple_rate_limit(max_requests=5, window_seconds=60))])
async def start(payload: StartInput, response: Response, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(market_user)):
    if user.profile_role != RoleType.FAMILY:
        raise forbidden()
    confirmed(user)
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    existing = await db.scalar(select(CareInquiry).where(CareInquiry.family_id == user.id, CareInquiry.caregiver_id == payload.caregiver_id))
    if existing:
        old=await db.scalar(select(InquiryMessage).where(InquiryMessage.author_id==user.id,InquiryMessage.client_id==payload.client_id))
        if old:
            if old.inquiry_id!=existing.id or old.text!=payload.text:raise AppError(409,'MESSAGE_REUSED','Este envío corresponde a otro texto o conversación.')
        else:
            if existing.status in ('accepted','discarded'):raise AppError(409,'INQUIRY_CLOSED','La consulta está cerrada. Conserva tu texto y abre el historial para reabrirla.')
            count=await db.scalar(select(func.count()).select_from(InquiryMessage).where(InquiryMessage.inquiry_id==existing.id))
            if count>=300:raise AppError(409,'MESSAGE_LIMIT','Esta consulta alcanzó el límite de mensajes del piloto.')
            db.add(InquiryMessage(inquiry_id=existing.id,author_id=user.id,client_id=payload.client_id,text=payload.text))
            existing.version+=1;await db.commit();background_tasks.add_task(notify_user,existing.caregiver_id,'inquiry',inquiry_id=existing.id,actor_id=user.id)
        return {**inquiry_dto(existing),'existing':True,'message_saved':True}
    listing = await db.scalar(select(CaregiverListing).join(User, User.id == CaregiverListing.user_id).where(CaregiverListing.user_id == payload.caregiver_id, CaregiverListing.published.is_(True), User.email_verified.is_(True), User.profile_role == RoleType.CAREGIVER, *await family_visible(db, CaregiverListing.user_id)).with_for_update(of=CaregiverListing))
    if listing is None:
        raise not_found()
    count = await db.scalar(select(func.count()).select_from(CareInquiry).where(CareInquiry.family_id == user.id))
    if count >= 50:
        raise AppError(409, 'INQUIRY_LIMIT', 'Alcanzaste el límite de 50 consultas del piloto.')
    replay = await db.scalar(select(InquiryMessage.id).where(InquiryMessage.author_id == user.id, InquiryMessage.client_id == payload.client_id))
    if replay:
        raise AppError(409, 'MESSAGE_REUSED', 'Este envío ya se utilizó en otra consulta.')
    row = CareInquiry(family_id=user.id, caregiver_id=payload.caregiver_id)
    db.add(row)
    await db.flush()
    db.add(InquiryMessage(inquiry_id=row.id, author_id=user.id, client_id=payload.client_id, text=payload.text))
    await db.commit()
    response.status_code = 201
    background_tasks.add_task(notify_user,payload.caregiver_id,'inquiry',inquiry_id=row.id,actor_id=user.id)
    return {**inquiry_dto(row), 'existing':False,'message_saved':True}


@router.get('/inquiries')
async def inbox(page: int = Query(1, ge=1), db: AsyncSession = Depends(get_db), user: User = Depends(market_user)):
    rows = list(await db.scalars(select(CareInquiry).where(or_(CareInquiry.family_id == user.id, CareInquiry.caregiver_id == user.id)).order_by(CareInquiry.created_at.desc(), CareInquiry.id.desc()).offset((page-1)*20).limit(21)))
    ids = {row.caregiver_id if user.id == row.family_id else row.family_id for row in rows[:20]}
    names = dict((await db.execute(select(User.id, User.full_name).where(User.id.in_(ids)))).all()) if ids else {}
    listings = dict((await db.execute(select(CaregiverListing.user_id, CaregiverListing.display_name).where(CaregiverListing.user_id.in_(ids), visible('caregiver_profile', CaregiverListing.user_id)))).all()) if ids and user.profile_role == RoleType.FAMILY else {}
    return {'items': [{**inquiry_dto(row), 'other_name': listings.get(row.caregiver_id) or names.get(row.caregiver_id if user.id == row.family_id else row.family_id, 'Integrante')} for row in rows[:20]], 'has_more': len(rows)>20}


@router.get('/inquiries/{inquiry_id}/messages')
async def history(inquiry_id: UUID, page: int = Query(1, ge=1), db: AsyncSession = Depends(get_db), user: User = Depends(market_user)):
    row = await participant(db, inquiry_id, user)
    rows = list((await db.execute(select(InquiryMessage,User.full_name).join(User,User.id==InquiryMessage.author_id).where(InquiryMessage.inquiry_id==row.id).order_by(InquiryMessage.created_at.desc(),InquiryMessage.id.desc()).offset((page-1)*30).limit(31))).all())
    return {**inquiry_dto(row),'viewer_user_id':user.id,'family_id':row.family_id,'caregiver_id':row.caregiver_id,'can_reopen':row.family_id==user.id and row.status in ('accepted','discarded'), 'can_accept': row.family_id == user.id and row.status == 'responded', 'items': [{'message_id': message.id, 'text': message.text, 'is_mine': message.author_id == user.id, 'created_at':message.created_at,'author_name':name} for message,name in reversed(rows[:30])], 'has_more': len(rows)>30}


@router.post('/inquiries/{inquiry_id}/messages', dependencies=[Depends(simple_rate_limit(max_requests=30, window_seconds=60))])
async def send(inquiry_id: UUID, payload: MessageInput, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(market_user)):
    confirmed(user)
    # Serializa también la clave de reintento por autor, incluso entre consultas.
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    row = await participant(db, inquiry_id, user, lock=True)
    old = await db.scalar(select(InquiryMessage).where(InquiryMessage.author_id == user.id, InquiryMessage.client_id == payload.client_id))
    if old:
        if old.inquiry_id != row.id or old.text != payload.text:
            raise AppError(409, 'MESSAGE_REUSED', 'Este identificador ya corresponde a otro envío.')
        return {'message_id': old.id}
    if row.status in ('accepted', 'discarded'):
        raise AppError(409, 'INQUIRY_CLOSED', 'Esta consulta está cerrada; puedes revisar su historial.')
    count = await db.scalar(select(func.count()).select_from(InquiryMessage).where(InquiryMessage.inquiry_id == row.id))
    if count >= 300:
        raise AppError(409, 'MESSAGE_LIMIT', 'Esta consulta alcanzó el límite de mensajes del piloto.')
    message = InquiryMessage(inquiry_id=row.id, author_id=user.id, client_id=payload.client_id, text=payload.text)
    db.add(message)
    if row.caregiver_id == user.id and row.status == 'pending':
        row.status = 'responded'
    row.version += 1
    await db.commit()
    background_tasks.add_task(notify_user,row.caregiver_id if row.family_id==user.id else row.family_id,'inquiry',inquiry_id=row.id,actor_id=user.id)
    return {'message_id': message.id}


@router.patch('/inquiries/{inquiry_id}')
async def change_state(inquiry_id: UUID, payload: StateInput, background_tasks:BackgroundTasks, db: AsyncSession = Depends(get_db), user: User = Depends(market_user)):
    confirmed(user)
    row = await participant(db, inquiry_id, user, lock=True)
    if row.version != payload.version:
        raise AppError(409, 'INQUIRY_CHANGED', 'Hay cambios nuevos. Actualiza la conversación antes de cerrarla.')
    if payload.status=='pending':
        if row.family_id!=user.id or row.status not in ('accepted','discarded'):raise AppError(409,'INVALID_TRANSITION','Solo la familia puede reabrir una consulta cerrada.')
        available=await db.scalar(select(CaregiverListing.user_id).where(CaregiverListing.user_id==row.caregiver_id,CaregiverListing.published.is_(True),*await family_visible(db,CaregiverListing.user_id)))
        if available is None:raise AppError(409,'CAREGIVER_UNAVAILABLE','Este perfil no está publicado. Conservas el historial, pero no admite nuevas consultas.')
    elif row.status in ('accepted', 'discarded') or (payload.status == 'accepted' and (row.family_id != user.id or row.status != 'responded')):
        raise AppError(409, 'INVALID_TRANSITION', 'Ese cambio de estado no está disponible para esta consulta.')
    row.status = payload.status
    row.version += 1
    await db.commit()
    background_tasks.add_task(notify_user,row.caregiver_id if row.family_id==user.id else row.family_id,'inquiry',inquiry_id=row.id,actor_id=user.id)
    return inquiry_dto(row)
