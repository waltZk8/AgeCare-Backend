"""An overdue confirmation is an operational alert, never proof of administration."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import DateTime, ForeignKey, UniqueConstraint, String, CheckConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class DoseAlert(Base):
    __tablename__ = 'dose_alerts'
    __table_args__ = (
        UniqueConstraint('dose_id', name='uq_dose_alert_dose'),
        UniqueConstraint('vital_id', name='uq_dose_alert_vital'),
        UniqueConstraint('help_id', name='uq_dose_alert_help'),
        UniqueConstraint('patient_id', 'event_client_id', name='uq_dose_alert_event'),
        CheckConstraint("(kind='dose' AND dose_id IS NOT NULL AND vital_id IS NULL AND event_client_id IS NULL) OR "
                        "(kind='vital' AND dose_id IS NULL AND vital_id IS NOT NULL AND event_client_id IS NULL) OR "
                        "(kind='fall' AND dose_id IS NULL AND vital_id IS NULL AND event_client_id IS NOT NULL AND event_at IS NOT NULL)",
                        name='ck_care_alert_source'),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'), index=True)
    dose_id: Mapped[UUID | None] = mapped_column(ForeignKey('scheduled_doses.id', ondelete='CASCADE'))
    kind: Mapped[str] = mapped_column(String(16), default='dose', server_default='dose')
    vital_id: Mapped[UUID | None] = mapped_column(ForeignKey('vital_readings.id', ondelete='CASCADE'))
    help_id: Mapped[UUID | None] = mapped_column(ForeignKey('help_alerts.id', ondelete='SET NULL'))
    event_client_id: Mapped[UUID | None] = mapped_column()
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source: Mapped[str | None] = mapped_column(String(24))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    attended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attended_by: Mapped[UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'))
    push_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
