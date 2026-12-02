"""Database tables (SQLAlchemy 2.0 typed ORM). Domain models live in market_core."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Predictable constraint names, so migrations can find and change them later.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Parent of every table class; collects them into one schema (Base.metadata)."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class InstrumentRow(Base):
    __tablename__ = "instruments"

    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    asset_class: Mapped[str] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(3))


class DailyCloseRow(Base):
    __tablename__ = "daily_closes"
    __table_args__ = (UniqueConstraint("symbol", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("instruments.symbol"))
    day: Mapped[date] = mapped_column(Date)
    close: Mapped[Decimal] = mapped_column(Numeric(precision=20, scale=8))
    source: Mapped[str] = mapped_column(String(50))


class PriceSnapshotRow(Base):
    __tablename__ = "price_snapshots"
    __table_args__ = (UniqueConstraint("symbol", "observed_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(ForeignKey("instruments.symbol"))
    # When the price was quoted at the exchange: supplied by the provider.
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    price: Mapped[Decimal] = mapped_column(Numeric(precision=20, scale=8))
    volume: Mapped[int | None] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(50))
    # When we stored it: filled in by Postgres.
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class BriefingRow(Base):
    """One morning briefing. Re-generating the same night replaces it (one per night+kind)."""

    __tablename__ = "briefings"
    __table_args__ = (UniqueConstraint("night", "kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    night: Mapped[date] = mapped_column(Date)  # local date the user went to sleep
    kind: Mapped[str] = mapped_column(String(20))  # "data_only" now; "agent" in step 8
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    body: Mapped[str] = mapped_column(Text)  # the readable briefing
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)  # structured data behind it
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class NewsArticleRow(Base):
    """A stored headline. The URL is unique: the same story from two feeds is stored once."""

    __tablename__ = "news_articles"

    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(Text, unique=True)
    title: Mapped[str] = mapped_column(Text)
    publisher: Mapped[str | None] = mapped_column(String(200))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    provider: Mapped[str] = mapped_column(String(50))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ArticleInstrumentRow(Base):
    """Which instruments an article was found for (one article can concern several)."""

    __tablename__ = "article_instruments"
    __table_args__ = (UniqueConstraint("article_id", "symbol"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("news_articles.id", ondelete="CASCADE"))
    symbol: Mapped[str] = mapped_column(ForeignKey("instruments.symbol"))
