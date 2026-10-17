"""Telemetría por círculo; procedencia simulada y Spike siempre separadas."""
from datetime import date, datetime
from uuid import UUID, uuid4
from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class WearableConnection(Base):
    __tablename__ = 'wearable_connections'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), unique=True)
    mode: Mapped[str] = mapped_column(String(16), default='disabled')
    version: Mapped[int] = mapped_column(Integer, default=1)


class WearableReading(Base):
    __tablename__ = 'wearable_readings'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    connection_id: Mapped[UUID] = mapped_column(ForeignKey('wearable_connections.id', ondelete='CASCADE'), index=True)
    source: Mapped[str] = mapped_column(String(16))
    metric: Mapped[str] = mapped_column(String(24))
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    duration_ms: Mapped[int] = mapped_column(Integer)
    value: Mapped[float] = mapped_column(Float)
    __table_args__ = (UniqueConstraint('connection_id', 'source', 'metric', 'measured_at', 'duration_ms', name='uq_wearable_sample'),)


class WearableImport(Base):
    __tablename__ = 'wearable_imports'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    connection_id: Mapped[UUID] = mapped_column(ForeignKey('wearable_connections.id', ondelete='CASCADE'), index=True)
    client_id: Mapped[UUID] = mapped_column()
    source: Mapped[str] = mapped_column(String(16))
    day: Mapped[date] = mapped_column(Date)
    imported: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint('connection_id', 'client_id', name='uq_wearable_import_retry'),)
