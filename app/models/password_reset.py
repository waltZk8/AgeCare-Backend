"""One-use recovery credentials. Raw tokens never enter the database."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import DateTime, ForeignKey, String, Index, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class PasswordReset(Base):
    __tablename__ = 'password_resets'
    __table_args__ = (Index('ix_password_resets_user_created', 'user_id', 'created_at'),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
