"""Capacidades por membresía; el perfil declarado no concede acceso a una ficha."""
from app.models.enums import RoleType
from app.core.exceptions import forbidden

COMMON = {'profile.read', 'controls.read', 'chat.read', 'circle.read', 'assistant.read'}
ROLE_CAPABILITIES = {
    RoleType.FAMILY: COMMON | {'photos.read', 'photos.write', 'controls.write', 'routine.read', 'routine.write', 'routine.status', 'chat.write'},
    RoleType.CAREGIVER: COMMON | {'photos.read', 'photos.write', 'controls.write', 'routine.read', 'routine.write', 'routine.status', 'chat.write'},
    RoleType.DOCTOR: COMMON | {'controls.write'},
    RoleType.ELDER: COMMON | {'photos.read', 'routine.read', 'routine.status', 'chat.write'},
}


def capabilities(membership):
    result = set(ROLE_CAPABILITIES.get(membership.role, set()))
    if getattr(membership, 'is_owner', False) and membership.role == RoleType.FAMILY:
        result |= {'profile.write', 'circle.invite'}
    return sorted(result)


def require_capability(membership, capability):
    if capability not in capabilities(membership):
        raise forbidden('Tu rol no permite realizar esta acción en este círculo.')
    return membership
