"""Capacidades por membresía; el perfil declarado no concede acceso a una ficha."""
from app.models.enums import RoleType
from app.core.exceptions import forbidden

COMMON = {'profile.read', 'controls.read', 'mood.read', 'circle.read', 'assistant.read', 'clinical_photos.read'}
MEDICATION_REMINDER_ROLES = (RoleType.CAREGIVER, RoleType.ELDER)
ROLE_CAPABILITIES = {
    RoleType.FAMILY: COMMON | {'clinical_photos.write', 'photos.read', 'photos.write', 'controls.write', 'routine.read', 'routine.write', 'routine.status', 'chat.read', 'chat.write', 'chat.images.write'},
    RoleType.CAREGIVER: COMMON | {'photos.read', 'controls.write', 'routine.read', 'routine.write', 'routine.status', 'chat.read', 'chat.write'},
    RoleType.DOCTOR: COMMON | {'controls.write', 'clinical_photos.write'},
    RoleType.ELDER: COMMON | {'photos.read', 'routine.read', 'routine.status', 'chat.read', 'chat.write', 'chat.images.write'},
}


def capabilities(membership):
    result = set(ROLE_CAPABILITIES.get(membership.role, set()))
    if membership.role in (RoleType.FAMILY, RoleType.CAREGIVER, RoleType.DOCTOR):
        result |= {'dose_alerts.read', 'dose_alerts.manage'}
        result |= {'vital_thresholds.read', 'falls.write'}
        result |= {'care_notes.read', 'care_notes.write'}
    if membership.role in (RoleType.CAREGIVER, RoleType.DOCTOR):
        result |= {'vital_thresholds.write'}
    if getattr(membership, 'is_owner', False) and membership.role == RoleType.FAMILY:
        result |= {'profile.write', 'circle.invite'}
    return sorted(result)


def require_capability(membership, capability):
    if capability not in capabilities(membership):
        raise forbidden('Tu rol no permite realizar esta acción en este círculo.')
    return membership
