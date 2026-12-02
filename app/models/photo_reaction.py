from uuid import UUID
from sqlalchemy import Boolean, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base

class PhotoReaction(Base):
    __tablename__ = 'photo_reactions'
    photo_id: Mapped[UUID] = mapped_column(ForeignKey('circle_photos.id', ondelete='CASCADE'), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
