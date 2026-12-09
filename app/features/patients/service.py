"""
Lógica de negocio del feature `patients`.
"""
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, forbidden, not_found
from app.features.patients.schemas import PatientCreateRequest
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.user import User


async def lock_circle_accounts(db: AsyncSession, user_ids: list[UUID]) -> None:
    # Restore may affect several family accounts. Lock them in a stable order.
    await db.execute(select(User.id).where(User.id.in_(user_ids))
                     .order_by(User.id).with_for_update(of=User))


async def ensure_family_circle_available(
    db: AsyncSession, user_ids: list[UUID], *, except_patient: UUID | None = None,
) -> None:
    """Call after locking these user rows for the duration of the write."""
    if not user_ids:
        return
    active = select(PatientMember.id).join(Patient).where(
        PatientMember.user_id.in_(user_ids), Patient.archived_at.is_(None),
    )
    if except_patient is not None:
        active = active.where(Patient.id != except_patient)
    if await db.scalar(active.limit(1)) is not None:
        raise AppError(
            409, 'FAMILY_CIRCLE_LIMIT',
            'Una cuenta Familia solo puede estar en un círculo activo. '
            'Si tú ya tienes uno, pide al responsable que retire tu acceso o, si es tu ficha, '
            'elimínala desde la app antes de continuar. Para restaurar, resuelve primero '
            'los vínculos de familiares que ya tengan otro círculo activo.',
        )


async def create_patient(db: AsyncSession, data: PatientCreateRequest, owner: User) -> Patient:
    """
    Crea el perfil del adulto mayor y registra automáticamente a `owner`
    (quien hace la petición) como familiar administrador del paciente,
    exactamente como exige el endpoint 4.1: "Quien lo crea queda registrado
    automáticamente como familiar administrador (owner) del paciente".

    Ambas escrituras (patient + patient_member) se hacen en la misma
    transacción: o se crean las dos, o no se crea ninguna. Un paciente sin
    ningún miembro sería un recurso huérfano e inaccesible para siempre.
    """
    if getattr(owner, "profile_role", RoleType.FAMILY) != RoleType.FAMILY:
        raise forbidden("Tu perfil se incorpora a un círculo mediante una invitación del familiar responsable.")
    await lock_circle_accounts(db, [owner.id])
    await ensure_family_circle_available(db, [owner.id])
    patient = Patient(
        full_name=data.full_name,
        birth_date=data.birth_date,
        sex=data.sex,
        photo_url=data.photo_url,
        conditions=data.conditions,
        notes=data.notes,
    )
    db.add(patient)
    await db.flush()  # asigna patient.id sin cerrar la transacción todavía

    membership = PatientMember(
        patient_id=patient.id,
        user_id=owner.id,
        role=RoleType.FAMILY,
        is_owner=True,
    )
    db.add(membership)

    await db.commit()
    await db.refresh(patient)
    return patient


async def get_patient_for_member(db: AsyncSession, patient_id: UUID, user: User) -> Patient:
    """
    Devuelve el paciente si `user` pertenece a su círculo de cuidado.

    * 404 NOT_FOUND si el paciente no existe en absoluto.
    * 403 FORBIDDEN si existe pero `user` no tiene membresía (no observa,
      no opera y no prescribe sobre él) -- misma semántica que el resto de
      los endpoints clínicos descritos en la sección 2.7 (matriz de
      permisos por rol).
    """
    patient = await db.scalar(select(Patient).where(Patient.id == patient_id,Patient.archived_at.is_(None)))
    if patient is None:
        raise not_found()

    is_member = any(m.user_id == user.id for m in patient.members)
    if not is_member:
        raise forbidden()

    return patient
