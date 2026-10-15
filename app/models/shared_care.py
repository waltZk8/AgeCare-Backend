"""Controles por fecha y galería privada del círculo."""
from datetime import date, datetime
from uuid import UUID, uuid4
from sqlalchemy import Date, DateTime, ForeignKey, Integer, LargeBinary, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class CareControl(Base):
    __tablename__ = 'care_controls'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), index=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'))
    control_date: Mapped[date] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CirclePhoto(Base):
    __tablename__ = 'circle_photos'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), index=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'))
    caption: Mapped[str] = mapped_column(String(200))
    image: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PhotoStorageLock(Base):
    """Fila única para serializar la cuota global de este piloto."""
    __tablename__ = 'photo_storage_lock'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
