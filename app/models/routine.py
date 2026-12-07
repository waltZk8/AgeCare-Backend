"""Actividades cotidianas del círculo, independientes de medicamentos y controles."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base
from app.core.file_crypto import EncryptedText


class RoutineActivity(Base):
    __tablename__ = 'routine_activities'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), index=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'))
    client_id: Mapped[UUID] = mapped_column()
    title: Mapped[str] = mapped_column(String(120))
    notes: Mapped[str] = mapped_column(EncryptedText, default='')
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_by: Mapped[UUID | None] = mapped_column(ForeignKey('users.id'), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint('patient_id', 'client_id', name='uq_routine_retry'),)
