from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.enums import RoleType
from app.core.capabilities import capabilities

router=APIRouter(tags=['account'])

class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    full_name: str = Field(min_length=2, max_length=120)

@router.patch('/users/me')
async def update_me(payload: AccountUpdate, response: Response, db: AsyncSession=Depends(get_db), user: User=Depends(get_current_user)):
    user.full_name = payload.full_name
    await db.commit()
    response.headers['Cache-Control'] = 'private, no-store'
    return await me(user)

@router.get('/users/me')
async def me(user:User=Depends(get_current_user)):
    return {'user_id':str(user.id),'full_name':user.full_name,'email':user.email,'profile_role':getattr(user,'profile_role',RoleType.FAMILY),'email_verified':getattr(user,'email_verified',False)}

@router.get('/patients')
async def patients(db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user),page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),archived:bool=False):
    statement=(select(Patient,PatientMember.role,PatientMember.is_owner).join(PatientMember,PatientMember.patient_id==Patient.id)
        .where(PatientMember.user_id==user.id,Patient.archived_at.is_not(None) if archived else Patient.archived_at.is_(None),PatientMember.is_owner.is_(True) if archived else True).order_by(Patient.created_at,Patient.id).offset((page-1)*page_size).limit(page_size))
    result=await db.execute(statement)
    from types import SimpleNamespace
    return {'items':[{'patient_id':str(patient.id),'full_name':patient.full_name,'birth_date':patient.birth_date,'version':getattr(patient,'version',1),'archived':getattr(patient,'archived_at',None) is not None,'role':role.value,'is_owner':is_owner,'capabilities':capabilities(SimpleNamespace(role=role,is_owner=is_owner))} for patient,role,is_owner in result.all()], 'page':page,'page_size':page_size}
