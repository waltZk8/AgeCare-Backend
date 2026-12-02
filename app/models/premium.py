from uuid import UUID,uuid4
from datetime import datetime
from sqlalchemy import Boolean,DateTime,ForeignKey,String,func
from sqlalchemy.orm import Mapped,mapped_column
from app.core.database import Base
class PremiumProfile(Base):
    __tablename__='premium_profiles'
    user_id: Mapped[UUID]=mapped_column(ForeignKey('caregiver_listings.user_id'),primary_key=True)
    featured: Mapped[bool]=mapped_column(Boolean,default=False)
class CareJobOffer(Base):
    __tablename__='care_job_offers'
    id: Mapped[UUID]=mapped_column(primary_key=True,default=uuid4)
    title: Mapped[str]=mapped_column(String(120))
    description: Mapped[str]=mapped_column(String(1000))
    contact: Mapped[str]=mapped_column(String(200))
    active: Mapped[bool]=mapped_column(Boolean,default=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),server_default=func.now())
