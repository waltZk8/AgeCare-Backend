"""Consentimiento, vinculación y deduplicación de las lecturas de wearables."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
    String, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.vital import VitalReading


class HealthConsent(Base):
    __tablename__ = "health_consents"
    __table_args__ = (
        UniqueConstraint("patient_id", "id", name="uq_health_consent_patient_id"),
        Index(
            "uq_health_consent_current", "patient_id", "scope", unique=True,
            postgresql_where=text("revoked_at IS NULL"),
            sqlite_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"))
    granted_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    granted_by_role: Mapped[str] = mapped_column(String(24))
    scope: Mapped[str] = mapped_column(String(32))
    policy_version: Mapped[str] = mapped_column(String(64))
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WearableConnection(Base):
    __tablename__ = "wearable_connections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["patient_id", "consent_id"], ["health_consents.patient_id", "health_consents.id"],
            name="fk_wearable_consent_patient", ondelete="CASCADE",
        ),
        CheckConstraint("status IN ('pending','active','revoked')", name="ck_wearable_status"),
        CheckConstraint("battery_pct BETWEEN 0 AND 100", name="ck_wearable_battery"),
        UniqueConstraint("provider", "provider_user_id", name="uq_wearable_provider_user"),
        Index(
            "uq_wearable_active_patient", "patient_id", unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(24))
    provider_user_id: Mapped[str] = mapped_column(String(128))
    provider_slug: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    consent_id: Mapped[UUID] = mapped_column()
    linked_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    battery_pct: Mapped[int | None] = mapped_column()
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderEvent(Base):
    __tablename__ = "provider_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_provider_event_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    provider: Mapped[str] = mapped_column(String(24))
    event_id: Mapped[str] = mapped_column(String(128))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16))


# Extensión declarativa del modelo existente dentro del alcance autorizado.
VitalReading.provider = mapped_column(String(24), nullable=True)
VitalReading.meta = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
VitalReading.__table__.append_constraint(
    CheckConstraint("source IN ('simulator','wearable','manual')", name="ck_vital_source")
)
