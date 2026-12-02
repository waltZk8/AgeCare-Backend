"""Marketplace reviews reuse visibility, signed-in identity and moderation."""
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import exists, func, select
from sqlalchemy.orm import aliased
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit
from app.features.marketplace import confirmed, family_visible, market_user
from app.features.moderation_removals import visible
from app.features.routine import utc
from app.models.caregiver_review import CaregiverReview
from app.models.marketplace import CaregiverListing, CareInquiry
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.enums import RoleType
from app.models.user import User

router = APIRouter(prefix='/marketplace/caregivers/{caregiver_id}/reviews', tags=['marketplace'])


async def accessible_listing(db, caregiver_id, user):
    if user.profile_role == RoleType.CAREGIVER:
        if caregiver_id != user.id:
            raise not_found()
        row = await db.get(CaregiverListing, caregiver_id)
    else:
        row = await db.scalar(select(CaregiverListing).join(User, User.id == CaregiverListing.user_id).where(
            CaregiverListing.user_id == caregiver_id, CaregiverListing.published.is_(True),
            User.profile_role == RoleType.CAREGIVER, User.email_verified.is_(True),
            *await family_visible(db, CaregiverListing.user_id)))
    if row is None:
        raise not_found()
    return row


async def eligible(db, caregiver_id, user):
    if user.profile_role != RoleType.FAMILY or not user.email_verified or caregiver_id == user.id:
        return False
    contacted = await db.scalar(select(exists().where(CareInquiry.family_id == user.id,
                                                    CareInquiry.caregiver_id == caregiver_id)))
    if contacted:
        return True
    other = aliased(PatientMember)
    return bool(await db.scalar(select(exists(select(PatientMember.id).join(Patient).join(
        other, other.patient_id == PatientMember.patient_id).where(Patient.archived_at.is_(None),
        PatientMember.user_id == user.id, other.user_id == caregiver_id)))))


async def review_summaries(db, caregiver_ids):
    if not caregiver_ids:
        return {}
    rows = await db.execute(select(CaregiverReview.caregiver_id, func.count(), func.avg(CaregiverReview.stars))
        .where(CaregiverReview.caregiver_id.in_(caregiver_ids), visible('review', CaregiverReview.id))
        .group_by(CaregiverReview.caregiver_id))
    return {ident: dict(review_count=count, rating_average=round(float(avg), 2)) for ident, count, avg in rows}


def dto(row, user):
    return dict(id=row.id, stars=row.stars, comment=row.comment, created_at=utc(row.created_at),
                author_label='Integrante de AgeCare', by_me=row.author_id == user.id)


@router.get('')
async def listing(caregiver_id: UUID, page: int = Query(1, ge=1), db=Depends(get_db), user=Depends(market_user)):
    await accessible_listing(db, caregiver_id, user)
    previous = await db.scalar(select(CaregiverReview).where(CaregiverReview.author_id == user.id,
                                                           CaregiverReview.caregiver_id == caregiver_id))
    rows = list(await db.scalars(select(CaregiverReview).where(CaregiverReview.caregiver_id == caregiver_id,
        visible('review', CaregiverReview.id)).order_by(CaregiverReview.created_at.desc(), CaregiverReview.id.desc())
        .offset((page-1)*20).limit(21)))
    summary = (await review_summaries(db, [caregiver_id])).get(caregiver_id, dict(review_count=0,rating_average=None))
    return dict(items=[dto(row, user) for row in rows[:20]], has_more=len(rows)>20, **summary,
                already_reviewed=previous is not None, can_review=previous is None and await eligible(db, caregiver_id, user))


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    stars: StrictInt = Field(ge=1, le=5)
    comment: str = Field(min_length=1, max_length=500, pattern=r'^[^\x00]+$')


@router.post('', status_code=201, dependencies=[Depends(simple_rate_limit(10, 60))])
async def create(caregiver_id: UUID, payload: ReviewInput, db=Depends(get_db), user=Depends(market_user)):
    if user.profile_role != RoleType.FAMILY or caregiver_id == user.id:
        raise forbidden()
    confirmed(user)
    # Serialize all review creations for this author; the unique constraint is the final guard.
    await db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    await accessible_listing(db, caregiver_id, user)
    previous = await db.scalar(select(CaregiverReview).where(CaregiverReview.author_id == user.id,
                                                           CaregiverReview.caregiver_id == caregiver_id))
    if previous is not None:
        if previous.stars != payload.stars or previous.comment != payload.comment:
            raise AppError(409, 'REVIEW_ALREADY_EXISTS', 'Ya registraste una reseña. Conservamos el texto; revisa el listado antes de volver a enviar.')
        return dto(previous, user)
    if not await eligible(db, caregiver_id, user):
        raise forbidden('Para reseñar necesitas contacto previo o compartir un círculo activo con esta cuidadora.')
    insert = sqlite_insert if db.get_bind().dialect.name == 'sqlite' else pg_insert
    ident = await db.scalar(insert(CaregiverReview).values(id=uuid4(), caregiver_id=caregiver_id,
        author_id=user.id, **payload.model_dump()).on_conflict_do_nothing(
            index_elements=['author_id', 'caregiver_id']).returning(CaregiverReview.id))
    if ident is None:
        row = await db.scalar(select(CaregiverReview).where(CaregiverReview.author_id == user.id,
                                                          CaregiverReview.caregiver_id == caregiver_id))
        if row.stars != payload.stars or row.comment != payload.comment:
            raise AppError(409, 'REVIEW_ALREADY_EXISTS', 'Ya registraste otra reseña. Conservamos el texto; revisa el listado.')
    else:
        row = await db.get(CaregiverReview, ident)
    await db.commit()
    return dto(row, user)
