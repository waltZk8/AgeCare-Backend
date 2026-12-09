"""Texto de pantalla del sistema. La ficha y sus detalles quedan en la app."""
from sqlalchemy import select

from app.models.enums import RoleType
from app.models.user import User

# Etiquetas neutras: el nombre de la cuenta no dice el género de la persona.
_ROLE_LABELS = {
    RoleType.FAMILY: 'Familiar', RoleType.CAREGIVER: 'Cuidador/a',
    RoleType.DOCTOR: 'Médico/a', RoleType.ELDER: 'Adulto mayor',
}


def bounded(text, limit=120):
    clean = ' '.join((text or '').split())
    return clean if len(clean) <= limit else clean[:limit - 1] + '…'


def chat_preview(text):
    """El mensaje tal como se escribió: solo lo reciben quienes pueden leer el chat."""
    return bounded(text) or 'Envió un mensaje.'


def actor_label(role, name):
    label = _ROLE_LABELS.get(role, 'Integrante')
    return bounded(f'{name} ({label})') if name else label


async def actor_name(db, actor_id, role=None):
    row = (await db.execute(select(User.full_name, User.profile_role)
                            .where(User.id == actor_id))).one_or_none()
    if row is None:
        return 'Integrante de AgeCare'
    name, profile = row
    return actor_label(role or profile, name)


def copy(title, body, **data):
    return {'title': bounded(title), 'body': bounded(body), **data}
