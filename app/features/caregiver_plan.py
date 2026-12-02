"""Four optional professional features. No payment or public activation route."""
from datetime import datetime,timezone
from uuid import UUID
from fastapi import APIRouter,Depends,Query,Response
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import select,exists,func
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError,forbidden,not_found
from app.models.enums import RoleType
from app.models.subscription import Subscription
from app.models.user import User
from app.models.premium import PremiumProfile,CareJobOffer
from app.models.marketplace import CaregiverListing
from app.models.shared_care import CareControl
from app.models.patient import Patient
from app.models.patient_member import PatientMember

FEATURES=('family_photos','job_offers','featured_profile','extended_reports')
PREMIUM_CODES=('gold','platinum','provider') # Existing codes; premium is an entitlement, not a charge.
router=APIRouter(prefix='/caregiver-plan',tags=['caregiver-plan'])
async def premium(db,user):
    return bool(await db.scalar(select(exists().where(Subscription.user_id==user.id,Subscription.status=='active',Subscription.plan_code.in_(PREMIUM_CODES)))))
async def require_feature(db,user,feature):
    if feature not in FEATURES:raise ValueError('Not a premium feature')
    if not await premium(db,user):raise AppError(402,'PREMIUM_REQUIRED','Disponible con el plan premium. Las funciones de cuidado diario siguen siendo gratuitas.')
async def caregiver(response:Response,user=Depends(get_current_user)):
    if user.profile_role!=RoleType.CAREGIVER:raise forbidden()
    response.headers['Cache-Control']='private, no-store'
    return user
async def set_caregiver_plan(db,user_id:UUID,enabled:bool):
    """Trusted administration/service use only. Caller owns transaction; no HTTP route."""
    if type(enabled) is not bool:raise ValueError('enabled must be boolean')
    user=await db.scalar(select(User).where(User.id==user_id).with_for_update())
    if user is None or user.profile_role!=RoleType.CAREGIVER:raise forbidden()
    current=await db.scalar(select(Subscription).where(Subscription.user_id==user_id,Subscription.status.in_(('active','unpaid'))).with_for_update())
    code='provider' if enabled else 'free'
    if current and current.status=='active' and ((enabled and current.plan_code in PREMIUM_CODES) or current.plan_code==code):return current
    now=datetime.now(timezone.utc)
    if current:current.status='cancelled';current.cancelled_at=now;await db.flush()
    row=Subscription(user_id=user_id,plan_code=code,status='active',started_at=now)
    db.add(row);await db.flush();return row

class OfferInput(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    title:str=Field(min_length=1,max_length=120,pattern=r'^[^\x00]+$')
    description:str=Field(min_length=1,max_length=1000,pattern=r'^[^\x00]+$')
    contact:str=Field(min_length=1,max_length=200,pattern=r'^[^\x00]+$')
async def publish_offer(db,payload:OfferInput):
    """Local trusted administration only; not exposed as a public write endpoint."""
    row=CareJobOffer(**payload.model_dump());db.add(row);await db.flush();return row

def featured_expression(user_column):
    return exists(select(PremiumProfile.user_id).join(Subscription,Subscription.user_id==PremiumProfile.user_id).where(PremiumProfile.user_id==user_column,PremiumProfile.featured.is_(True),Subscription.status=='active',Subscription.plan_code.in_(PREMIUM_CODES)))

@router.get('')
async def state(db=Depends(get_db),user=Depends(caregiver)):
    enabled=await premium(db,user)
    return {'plan':'premium' if enabled else 'free','features':{key:enabled for key in FEATURES},'featured':bool(await db.scalar(select(PremiumProfile.featured).where(PremiumProfile.user_id==user.id))) and enabled,'billing_enabled':False}
class FeaturedInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:bool=Field(strict=True)
@router.put('/featured')
async def featured(payload:FeaturedInput,db=Depends(get_db),user=Depends(caregiver)):
    await db.scalar(select(User.id).where(User.id==user.id).with_for_update())
    await require_feature(db,user,'featured_profile')
    if await db.get(CaregiverListing,user.id) is None:raise not_found()
    row=await db.get(PremiumProfile,user.id)
    if row is None:row=PremiumProfile(user_id=user.id);db.add(row)
    row.featured=payload.enabled;await db.commit();return {'featured':payload.enabled}
@router.get('/offers')
async def offers(page:int=Query(1,ge=1),db=Depends(get_db),user=Depends(caregiver)):
    await require_feature(db,user,'job_offers')
    rows=list(await db.scalars(select(CareJobOffer).where(CareJobOffer.active.is_(True)).order_by(CareJobOffer.created_at.desc(),CareJobOffer.id.desc()).offset((page-1)*20).limit(21)))
    return {'items':[{'id':r.id,'title':r.title,'description':r.description,'contact':r.contact} for r in rows[:20]],'has_more':len(rows)>20}
def own_history(user):
    return select(CareControl).join(Patient,Patient.id==CareControl.patient_id).join(PatientMember,PatientMember.patient_id==Patient.id).where(CareControl.author_id==user.id,PatientMember.user_id==user.id,Patient.archived_at.is_(None),PatientMember.role==RoleType.CAREGIVER)
@router.get('/history')
async def history(page:int=Query(1,ge=1),db=Depends(get_db),user=Depends(caregiver)):
    await require_feature(db,user,'extended_reports')
    rows=list(await db.scalars(own_history(user).order_by(CareControl.control_date.desc(),CareControl.id.desc()).offset((page-1)*50).limit(51)))
    return {'items':[{'id':r.id,'date':r.control_date,'kind':r.kind,'text':r.notes} for r in rows[:50]],'has_more':len(rows)>50}
@router.get('/report')
async def report(db=Depends(get_db),user=Depends(caregiver)):
    await require_feature(db,user,'extended_reports')
    scoped=own_history(user).subquery()
    counts=(await db.execute(select(scoped.c.kind,func.count()).group_by(scoped.c.kind))).all()
    # A single scoped subquery is used below; no circle identifiers are exported.
    return {'csv':'tipo,cantidad\n'+'\n'.join(f'{kind},{count}' for kind,count in counts)}
