"""Suscripciones de las cuentas.

La app no cobra. La función interna de administración de L6 registra aquí
el plan de cuidadora sin escribir resultados de cobro. La consola puede leer
plan, estado, fechas y resultado del último cobro por la vista existente
app_reportes.admin_suscripciones; los campos de cobro se conservan sin alteración.
"""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Uuid, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

PLAN_CODES = ("free", "gold", "platinum", "provider")
STATUSES = ("active", "cancelled", "unpaid")
CHARGE_RESULTS = ("paid", "rejected", "pending")


def _choices(values):
    return ", ".join(f"'{value}'" for value in values)


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint(f"plan_code IN ({_choices(PLAN_CODES)})", name="ck_subscriptions_plan_code"),
        CheckConstraint(f"status IN ({_choices(STATUSES)})", name="ck_subscriptions_status"),
        CheckConstraint(
            f"last_charge_status IS NULL OR last_charge_status IN ({_choices(CHARGE_RESULTS)})",
            name="ck_subscriptions_last_charge_status"),
        CheckConstraint("status <> 'cancelled' OR cancelled_at IS NOT NULL", name="ck_subscriptions_cancelled_at"),
        CheckConstraint("(last_charge_status IS NULL) = (last_charge_at IS NULL)", name="ck_subscriptions_last_charge"),
        Index("ix_subscriptions_user_id", "user_id"),
        # Una sola suscripción vigente por cuenta; las canceladas quedan como historial.
        Index("uq_subscriptions_open_per_user", "user_id", unique=True,
              postgresql_where=text("status IN ('active', 'unpaid')"),
              sqlite_where=text("status IN ('active', 'unpaid')")),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    plan_code: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_charge_status: Mapped[str | None] = mapped_column(String(16))
    last_charge_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
