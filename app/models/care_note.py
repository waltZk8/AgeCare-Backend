"""Append-only incident and shift handover records."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base
from app.core.file_crypto import EncryptedText

class CareNote(Base):
    __tablename__ = 'care_notes'
    __table_args__ = (
        UniqueConstraint('patient_id', 'author_id', 'client_id', name='uq_care_note_request'),
        CheckConstraint("kind IN ('incident','handover')", name='ck_care_note_kind'),
        CheckConstraint("(kind='incident' AND incident_type IS NOT NULL) OR (kind='handover' AND incident_type IS NULL)", name='ck_care_note_type'),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), index=True)
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'))
    client_id: Mapped[UUID] = mapped_column()
    request_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    incident_type: Mapped[str | None] = mapped_column(String(60))
    body: Mapped[str] = mapped_column(EncryptedText)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
