"""Circle-scoped, immutable incident and shift handover notes."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from app.api.deps import get_current_user
from app.core.capabilities import require_capability
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rate_limit import simple_rate_limit
from app.features.circle_router import member
from app.features.routine import utc
from app.models.care_note import CareNote
from app.models.user import User

router = APIRouter(prefix='/patients/{patient_id}/care-notes', tags=['care-notes'])

class NoteInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    client_id: UUID
    kind: Literal['incident','handover']
    incident_type: str | None = Field(default=None, min_length=1, max_length=60)
    body: str = Field(min_length=1, max_length=1200)
    occurred_at: AwareDatetime | None = None
    @model_validator(mode='after')
    def consistent_type(self):
        if (self.kind == 'incident') != (self.incident_type is not None):
            raise ValueError('Un incidente requiere tipo; una nota de relevo no lleva tipo de incidente.')
        if self.occurred_at and self.occurred_at > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError('La fecha del incidente no puede estar en el futuro.')
        return self

def dto(row, author):
    return dict(id=row.id,kind=row.kind,incident_type=row.incident_type,body=row.body,
                occurred_at=utc(row.occurred_at),created_at=utc(row.created_at),
                author_id=row.author_id,author=author or 'Sin autor')

@router.get('')
async def listing(patient_id:UUID,response:Response,page:int=Query(1,ge=1),kind:Literal['incident','handover']|None=None,
                  db=Depends(get_db),user=Depends(get_current_user)):
    membership=await member(db,patient_id,user)
    require_capability(membership,'care_notes.read')
    query=select(CareNote,User.full_name).outerjoin(User,User.id==CareNote.author_id).where(CareNote.patient_id==patient_id)
    if kind:query=query.where(CareNote.kind==kind)
    rows=list(await db.execute(query.order_by(CareNote.occurred_at.desc(),CareNote.created_at.desc(),CareNote.id.desc()).offset((page-1)*20).limit(21)))
    response.headers['Cache-Control']='private, no-store'
    return dict(items=[dto(row,name) for row,name in rows[:20]],has_more=len(rows)>20)

@router.post('',status_code=201,dependencies=[Depends(simple_rate_limit(20,60))])
async def create(patient_id:UUID,payload:NoteInput,db=Depends(get_db),user=Depends(get_current_user)):
    membership=await member(db,patient_id,user,lock=True)
    require_capability(membership,'care_notes.write')
    digest=hashlib.sha256(json.dumps(payload.model_dump(mode='json'),sort_keys=True).encode()).hexdigest()
    previous=await db.scalar(select(CareNote).where(CareNote.patient_id==patient_id,CareNote.author_id==user.id,CareNote.client_id==payload.client_id))
    if previous:
        if previous.request_hash != digest:
            raise AppError(409,'CARE_NOTE_CHANGED','La solicitud ya corresponde a otro texto. Revisa el registro antes de volver a enviarlo.')
        return dto(previous,user.full_name)
    row=CareNote(patient_id=patient_id,author_id=user.id,client_id=payload.client_id,request_hash=digest,
                 kind=payload.kind,incident_type=payload.incident_type,body=payload.body,
                 occurred_at=payload.occurred_at.astimezone(timezone.utc) if payload.occurred_at else datetime.now(timezone.utc))
    db.add(row);await db.commit();await db.refresh(row)
    return dto(row,user.full_name)
