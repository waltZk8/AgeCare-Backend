"""Conversaciones privadas con el asistente: una persona, una ficha y un perfil."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.file_crypto import EncryptedText


class AssistantConversation(Base):
    __tablename__ = 'assistant_conversations'
    __table_args__ = (Index('ix_assistant_conversation_owner', 'user_id', 'patient_id', 'last_message_at'),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    patient_id: Mapped[UUID] = mapped_column(ForeignKey('patients.id', ondelete='CASCADE'))
    user_id: Mapped[UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    # Perfil con el que se respondió. Si cambia, la conversación deja de verse.
    role: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(EncryptedText)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AssistantMessage(Base):
    __tablename__ = 'assistant_messages'
    __table_args__ = (CheckConstraint("sender IN ('user','assistant')", name='ck_assistant_sender'),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey('assistant_conversations.id', ondelete='CASCADE'), index=True)
    sender: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(EncryptedText)
    # JSON con las fuentes: sus etiquetas nombran registros médicos.
    detail: Mapped[str] = mapped_column(EncryptedText, default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
