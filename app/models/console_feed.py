from datetime import datetime

from sqlalchemy import JSON, DateTime, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ConsoleFeedItem(Base):
    __tablename__ = "console_feed_items"

    feed: Mapped[str] = mapped_column(Text, primary_key=True)
    item_id: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))


class ConsoleFeedCursor(Base):
    __tablename__ = "console_feed_cursors"

    feed: Mapped[str] = mapped_column(Text, primary_key=True)
    since: Mapped[str | None] = mapped_column(Text)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
