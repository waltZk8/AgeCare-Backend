"""One immutable review per account and caregiver; public identity is minimal."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class CaregiverReview(Base):
    __tablename__ = 'caregiver_reviews'
    __table_args__ = (
        UniqueConstraint('author_id', 'caregiver_id', name='uq_caregiver_review_author'),
        CheckConstraint('stars >= 1 AND stars <= 5', name='ck_caregiver_review_stars'),
        CheckConstraint('length(comment) >= 1 AND length(comment) <= 500', name='ck_caregiver_review_comment'),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    caregiver_id: Mapped[UUID] = mapped_column(ForeignKey('caregiver_listings.user_id'), index=True)
    author_id: Mapped[UUID] = mapped_column(ForeignKey('users.id'))
    stars: Mapped[int] = mapped_column(Integer)
    comment: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
