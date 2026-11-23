"""Acceso al círculo, mensajes y confirmación de correo."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import DateTime, Enum, ForeignKey, String, Text, LargeBinary, Integer, Index, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base
from app.models.enums import RoleType

class CircleInvitation(Base):
    __tablename__ = "circle_invitations"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    email: Mapped[str] = mapped_column(String(255))
    role: Mapped[RoleType] = mapped_column(Enum(RoleType, name="role_type", values_callable=lambda enum: [role.value for role in enum]))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_status: Mapped[str] = mapped_column(String(24),default="unknown",server_default="unknown")
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

class CircleMessage(Base):
    __tablename__ = "circle_messages"
    __table_args__=(Index("uq_circle_message_client","author_id","client_id",unique=True),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey("patients.id", ondelete="CASCADE"), index=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    author_role: Mapped[RoleType] = mapped_column(Enum(RoleType, name="role_type", values_callable=lambda enum: [role.value for role in enum]))
    text: Mapped[str] = mapped_column(Text)
    client_id: Mapped[UUID | None] = mapped_column()
    request_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class EmailConfirmation(Base):
    __tablename__ = "email_confirmations"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class CircleAttachment(Base):
    __tablename__='circle_attachments'
    message_id: Mapped[UUID] = mapped_column(ForeignKey('circle_messages.id',ondelete='CASCADE'),primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id',ondelete='CASCADE'),index=True)
    kind: Mapped[str] = mapped_column(String(8))
    media_type: Mapped[str] = mapped_column(String(40))
    size_bytes: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    content: Mapped[bytes] = mapped_column(LargeBinary,deferred=True)
