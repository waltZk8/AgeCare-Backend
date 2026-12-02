"""Private moderation requests captured in AgeCare."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, JSON, Integer, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ContentReport(Base):
    __tablename__ = "content_reports"
    __table_args__ = (CheckConstraint(
        "content_type IN ('caregiver_profile','message','photo','news','review')", name="ck_report_content_type",
    ),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    reporter_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    content_type: Mapped[str] = mapped_column(String(32))
    content_ref: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    console_state: Mapped[str] = mapped_column(String(16), default='pending', server_default='pending')
    console_payload: Mapped[dict | None] = mapped_column(JSON)
    console_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    console_last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    console_next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    console_error_code: Mapped[str | None] = mapped_column(String(64))
