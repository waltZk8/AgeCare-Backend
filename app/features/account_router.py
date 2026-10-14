from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.models.patient import Patient
from app.models.patient_member import PatientMember

router=APIRouter(tags=['account'])

@router.get('/users/me')
async def me(user:User=Depends(get_current_user)):
    return {'user_id':str(user.id),'full_name':user.full_name,'email':user.email}

@router.get('/patients')
async def patients(db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user),page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100)):
    statement=(select(Patient,PatientMember.role).join(PatientMember,PatientMember.patient_id==Patient.id)
        .where(PatientMember.user_id==user.id).order_by(Patient.created_at,Patient.id).offset((page-1)*page_size).limit(page_size))
    result=await db.execute(statement)
    return {'items':[{'patient_id':str(patient.id),'full_name':patient.full_name,'birth_date':patient.birth_date,'role':role.value} for patient,role in result.all()], 'page':page,'page_size':page_size}
