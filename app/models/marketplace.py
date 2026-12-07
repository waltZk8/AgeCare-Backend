"""Perfiles voluntarios y consultas comerciales; independientes de pacientes."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, CheckConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base
from app.core.file_crypto import EncryptedText


class CaregiverListing(Base):
    __tablename__ = 'caregiver_listings'
    user_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(80))
    commune: Mapped[str] = mapped_column(String(80))
    introduction: Mapped[str] = mapped_column(Text)
    services: Mapped[str] = mapped_column(String(400))
    availability: Mapped[str] = mapped_column(String(200))
    years_experience: Mapped[int] = mapped_column(Integer)
    published: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Huella del perfil que la consola ya recibió.
    console_digest: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (CheckConstraint('years_experience >= 0 AND years_experience <= 60'),)


class CareInquiry(Base):
    __tablename__ = 'care_inquiries'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    family_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'), index=True)
    caregiver_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'), index=True)
    status: Mapped[str] = mapped_column(String(16), default='pending')
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        UniqueConstraint('family_id', 'caregiver_id', name='uq_care_inquiry_pair'),
        CheckConstraint("status IN ('pending', 'responded', 'accepted', 'discarded')"),
    )


class InquiryMessage(Base):
    __tablename__ = 'inquiry_messages'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    inquiry_id: Mapped[UUID] = mapped_column(ForeignKey('care_inquiries.id', ondelete='CASCADE'), index=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'))
    client_id: Mapped[UUID] = mapped_column()
    text: Mapped[str] = mapped_column(EncryptedText)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint('author_id', 'client_id', name='uq_inquiry_message_retry'),)
