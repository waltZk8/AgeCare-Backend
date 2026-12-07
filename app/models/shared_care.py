"""Controles por fecha y galería privada del círculo."""
from datetime import date, datetime
from uuid import UUID, uuid4
from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base
from app.core.file_crypto import EncryptedBytes, EncryptedText


class CareControl(Base):
    __tablename__ = 'care_controls'
    __table_args__ = (CheckConstraint("kind IN ('control','exam','instruction','note')", name='ck_control_kind'),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), index=True)
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), default='control', server_default='control')
    edited_by_id: Mapped[UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    control_date: Mapped[date] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(EncryptedText)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CirclePhoto(Base):
    __tablename__ = 'circle_photos'
    __table_args__ = (
        CheckConstraint("category IN ('general', 'clinical')", name='ck_photo_category'),
        CheckConstraint("control_id IS NULL OR category = 'clinical'", name='ck_photo_control_category'),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), index=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'))
    caption: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(16), default='general', server_default='general')
    control_id: Mapped[UUID | None] = mapped_column(ForeignKey('care_controls.id', ondelete='SET NULL'), nullable=True)
    image: Mapped[bytes] = mapped_column(EncryptedBytes, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PhotoStorageLock(Base):
    """Fila única para serializar la cuota global de este piloto."""
    __tablename__ = 'photo_storage_lock'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class ControlAttachment(Base):
    __tablename__ = 'control_attachments'
    __table_args__ = (UniqueConstraint('control_id', 'client_id', name='uq_attachment_client'),
                     CheckConstraint('byte_size > 0 AND byte_size <= 5242880', name='ck_attachment_size'))
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    control_id: Mapped[UUID] = mapped_column(ForeignKey('care_controls.id', ondelete='CASCADE'), index=True)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), index=True)
    client_id: Mapped[UUID] = mapped_column()
    filename: Mapped[str] = mapped_column(String(120))
    media_type: Mapped[str] = mapped_column(String(100))
    byte_size: Mapped[int] = mapped_column(Integer)
    source_hash: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(EncryptedBytes, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
