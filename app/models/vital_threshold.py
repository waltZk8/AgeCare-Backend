"""Patient-specific technical thresholds; not a clinical prescription."""
from datetime import datetime
from uuid import UUID
from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class VitalThreshold(Base):
    __tablename__ = 'vital_thresholds'
    __table_args__ = (CheckConstraint(
        'heart_min >= 20 AND heart_min < heart_max AND heart_max <= 300 AND '
        'spo2_min >= 50 AND spo2_min < spo2_max AND spo2_max <= 100',
        name='ck_vital_threshold_ranges'),)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), primary_key=True)
    heart_min: Mapped[float] = mapped_column(Float, default=60)
    heart_max: Mapped[float] = mapped_column(Float, default=100)
    spo2_min: Mapped[float] = mapped_column(Float, default=95)
    spo2_max: Mapped[float] = mapped_column(Float, default=100)
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
