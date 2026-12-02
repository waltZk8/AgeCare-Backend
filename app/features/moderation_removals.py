"""Filtro único para que lo rechazado no vuelva a aparecer en ninguna lectura."""
from sqlalchemy import select

from app.models.moderation import ModerationRemoval


def visible(item_type, column):
    """Condición SQL: `column` no corresponde a un elemento retirado."""
    return column.notin_(select(ModerationRemoval.item_id).where(ModerationRemoval.item_type == item_type))


async def is_removed(db, item_type, item_id):
    return await db.get(ModerationRemoval, (item_type, item_id)) is not None
