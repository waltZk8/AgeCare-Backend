"""Fichas del círculo: alta, lectura autorizada y administración recuperable por su responsable."""
from uuid import UUID
from datetime import datetime,timezone
from sqlalchemy import select,update
from app.models.circle import CircleInvitation
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.enums import RoleType
from app.core.exceptions import AppError,forbidden,not_found
from app.features.patients.schemas import PatientEditRequest,PatientVersionRequest

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.features.patients.schemas import (
    PatientCreateRequest,
    PatientCreateResponse,
    PatientDetailResponse,
)
from app.features.patients.service import (
    create_patient, ensure_family_circle_available, get_patient_for_member, lock_circle_accounts,
)
from app.models.user import User

router = APIRouter(prefix="/patients", tags=["patients"])


@router.post(
    "",
    response_model=PatientCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Crear el perfil del adulto mayor",
)
async def create_patient_endpoint(
    payload: PatientCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PatientCreateResponse:
    """
    Crea el paciente y registra a `current_user` como familiar administrador
    (owner) en `patient_members`. Requiere una cuenta Familia autenticada. Los otros perfiles se incorporan mediante invitación.
    """
    patient = await create_patient(db, payload, owner=current_user)
    return PatientCreateResponse(
        patient_id=patient.id,
        full_name=patient.full_name,
        created_at=patient.created_at,
    )


@router.get(
    "/{patient_id}",
    response_model=PatientDetailResponse,
    summary="Detalle de paciente",
)
async def get_patient_endpoint(
    patient_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PatientDetailResponse:
    """
    Devuelve el perfil completo del paciente si `current_user` pertenece a
    su círculo de cuidado (ver get_patient_for_member). `wearable` viaja en
    `null`: la vinculación de dispositivos es del módulo de Vitals
    (Sprint 3), no de este hito.
    """
    patient = await get_patient_for_member(db, patient_id, current_user)
    owner_name=await db.scalar(select(User.full_name).join(PatientMember,PatientMember.user_id==User.id).where(PatientMember.patient_id==patient.id,PatientMember.is_owner.is_(True)).limit(1))
    membership = next(m for m in patient.members if m.user_id == current_user.id)
    return PatientDetailResponse(
        patient_id=patient.id,
        full_name=patient.full_name,
        birth_date=patient.birth_date,
        sex=patient.sex,
        photo_url=patient.photo_url,
        conditions=patient.conditions,
        notes=patient.notes,
        wearable=None,version=patient.version,owner_name=owner_name,
        role=membership.role, is_owner=membership.is_owner,
    )


async def owned_record(db,patient_id,user,version):
    row=await db.scalar(select(Patient).where(Patient.id==patient_id).with_for_update().execution_options(populate_existing=True))
    if row is None:raise not_found()
    owner=await db.scalar(select(PatientMember.id).where(PatientMember.patient_id==patient_id,PatientMember.user_id==user.id,PatientMember.is_owner.is_(True),PatientMember.role==RoleType.FAMILY))
    if owner is None:raise forbidden('Solo el familiar responsable puede editar, archivar o restaurar esta ficha.')
    if row.version!=version:raise AppError(409,'PATIENT_VERSION_CONFLICT','La ficha cambió en otra pantalla. Actualiza el listado y revisa los datos antes de guardar.')
    return row

@router.patch('/{patient_id}')
async def edit_patient(patient_id:UUID,payload:PatientEditRequest,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    row=await owned_record(db,patient_id,user,payload.version)
    if row.archived_at:raise AppError(409,'PATIENT_ARCHIVED','Restaura la ficha antes de editarla.')
    row.full_name,row.birth_date,row.notes=payload.full_name,payload.birth_date,payload.notes
    row.version+=1;await db.commit()
    return {'patient_id':row.id,'version':row.version,'full_name':row.full_name}

@router.post('/{patient_id}/archive')
async def archive_patient(patient_id:UUID,payload:PatientVersionRequest,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    row=await owned_record(db,patient_id,user,payload.version)
    if row.archived_at is None:
        row.archived_at=datetime.now(timezone.utc);row.version+=1
        await db.execute(update(CircleInvitation).where(CircleInvitation.patient_id==patient_id,CircleInvitation.accepted_at.is_(None)).values(expires_at=row.archived_at))
        await db.commit()
    return {'patient_id':row.id,'version':row.version,'archived':True}

@router.post('/{patient_id}/restore')
async def restore_patient(patient_id:UUID,payload:PatientVersionRequest,db:AsyncSession=Depends(get_db),user:User=Depends(get_current_user)):
    row=await owned_record(db,patient_id,user,payload.version)
    if row.archived_at is not None:
        family_ids = list(await db.scalars(select(User.id).join(
            PatientMember, PatientMember.user_id == User.id
        ).where(PatientMember.patient_id == patient_id, User.profile_role == RoleType.FAMILY)))
        await lock_circle_accounts(db, family_ids)
        await ensure_family_circle_available(db, family_ids, except_patient=patient_id)
        row.archived_at = None
        row.version += 1
        await db.commit()
    return {'patient_id':row.id,'version':row.version,'archived':False}
