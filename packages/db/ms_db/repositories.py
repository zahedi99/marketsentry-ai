"""Repositories: the only code that reads or writes the database.

Callers pass domain models (market_core) in and get domain models back; ORM rows
never leave this module. Functions don't commit: the caller owns the transaction,
so a job can save many things and commit them together (or roll them all back).

Writes are idempotent (INSERT ... ON CONFLICT), so re-running a job never creates
duplicates: a requirement for worker jobs.
"""

from collections.abc import Iterable, Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.orm import Session

from market_core.models import AssetClass, DailyClose, Instrument, NewsArticle, PriceSnapshot
from ms_db.models import (
    ArticleInstrumentRow,
    BriefingRow,
    DailyCloseRow,
    InstrumentRow,
    NewsArticleRow,
    PriceSnapshotRow,
)


def _key(symbol: str) -> str:
    return symbol.strip().upper()


# --- instruments ----------------------------------------------------------------


def upsert_instrument(session: Session, instrument: Instrument) -> None:
    """Insert an instrument, or update its details if the symbol already exists."""
    values = {
        "symbol": instrument.symbol,
        "name": instrument.name,
        "asset_class": instrument.asset_class.value,
        "currency": instrument.currency,
    }
    stmt = insert(InstrumentRow).values(values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[InstrumentRow.symbol],
        set_={k: stmt.excluded[k] for k in ("name", "asset_class", "currency")},
    )
    session.execute(stmt)


def _to_instrument(row: InstrumentRow) -> Instrument:
    return Instrument(
        symbol=row.symbol,
        name=row.name,
        asset_class=AssetClass(row.asset_class),
        currency=row.currency,
    )


def get_instrument(session: Session, symbol: str) -> Instrument | None:
    row = session.scalars(select(InstrumentRow).where(InstrumentRow.symbol == _key(symbol))).first()
    return None if row is None else _to_instrument(row)


def list_instruments(session: Session) -> list[Instrument]:
    """Every instrument on the watchlist, sorted by symbol."""
    rows = session.scalars(select(InstrumentRow).order_by(InstrumentRow.symbol))
    return [_to_instrument(row) for row in rows]


# --- daily closes ---------------------------------------------------------------


def save_daily_closes(session: Session, closes: Iterable[DailyClose], source: str) -> int:
    """Store closes, skipping any (symbol, day) already stored. Returns how many were new."""
    values = [
        {"symbol": _key(c.symbol), "day": c.day, "close": c.close, "source": source} for c in closes
    ]
    if not values:
        return 0
    stmt = (
        insert(DailyCloseRow)
        .values(values)
        .on_conflict_do_nothing(index_elements=[DailyCloseRow.symbol, DailyCloseRow.day])
        .returning(DailyCloseRow.id)
    )
    return len(session.execute(stmt).all())


def get_daily_closes(session: Session, symbol: str, start: date, end: date) -> list[DailyClose]:
    """Closes for one symbol with start <= day <= end, oldest first."""
    if start > end:
        raise ValueError(f"start date {start} is after end date {end}")
    rows = session.scalars(
        select(DailyCloseRow)
        .where(
            DailyCloseRow.symbol == _key(symbol),
            DailyCloseRow.day >= start,
            DailyCloseRow.day <= end,
        )
        .order_by(DailyCloseRow.day)
    )
    return [DailyClose(symbol=r.symbol, day=r.day, close=r.close) for r in rows]


# --- price snapshots ------------------------------------------------------------


def save_snapshot(session: Session, snapshot: PriceSnapshot, source: str) -> bool:
    """Store a snapshot. Returns False if this (symbol, observed_at) was already stored."""
    stmt = (
        insert(PriceSnapshotRow)
        .values(
            symbol=snapshot.symbol,
            observed_at=snapshot.observed_at,
            price=snapshot.price,
            volume=snapshot.volume,
            source=source,
        )
        .on_conflict_do_nothing(
            index_elements=[PriceSnapshotRow.symbol, PriceSnapshotRow.observed_at]
        )
        .returning(PriceSnapshotRow.id)
    )
    return session.execute(stmt).first() is not None


def latest_snapshots(
    session: Session, symbols: Sequence[str] | None = None
) -> dict[str, PriceSnapshot]:
    """The most recent stored snapshot per symbol (all symbols, or just those given)."""
    query = (
        select(PriceSnapshotRow)
        .ext(distinct_on(PriceSnapshotRow.symbol))  # Postgres DISTINCT ON (symbol)
        .order_by(PriceSnapshotRow.symbol, PriceSnapshotRow.observed_at.desc())
    )
    if symbols is not None:
        query = query.where(PriceSnapshotRow.symbol.in_([_key(s) for s in symbols]))
    return {
        row.symbol: PriceSnapshot(
            symbol=row.symbol,
            observed_at=row.observed_at,
            price=row.price,
            volume=row.volume,
        )
        for row in session.scalars(query)
    }


def price_at_or_before(session: Session, symbol: str, moment: datetime) -> PriceSnapshot | None:
    """The last stored snapshot quoted at or before `moment` (None if there is none)."""
    row = session.scalars(
        select(PriceSnapshotRow)
        .where(PriceSnapshotRow.symbol == _key(symbol), PriceSnapshotRow.observed_at <= moment)
        .order_by(PriceSnapshotRow.observed_at.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    return PriceSnapshot(
        symbol=row.symbol, observed_at=row.observed_at, price=row.price, volume=row.volume
    )


# --- briefings ------------------------------------------------------------------


def save_briefing(
    session: Session,
    *,
    night: date,
    kind: str,
    window_start: datetime,
    window_end: datetime,
    body: str,
    payload: dict[str, Any],
) -> None:
    """Store a briefing; generating the same night and kind again replaces it."""
    values = {
        "night": night,
        "kind": kind,
        "window_start": window_start,
        "window_end": window_end,
        "body": body,
        "payload": payload,
    }
    stmt = insert(BriefingRow).values(values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[BriefingRow.night, BriefingRow.kind],
        set_={
            "window_start": stmt.excluded.window_start,
            "window_end": stmt.excluded.window_end,
            "body": stmt.excluded.body,
            "payload": stmt.excluded.payload,
            "generated_at": func.now(),
        },
    )
    session.execute(stmt)


def get_briefing_body(session: Session, night: date, kind: str = "data_only") -> str | None:
    """The stored text of one night's briefing, if it exists."""
    return session.scalars(
        select(BriefingRow.body).where(BriefingRow.night == night, BriefingRow.kind == kind)
    ).first()


# --- news -----------------------------------------------------------------------


def save_articles(session: Session, symbol: str, articles: Iterable[NewsArticle]) -> int:
    """Store articles and link them to `symbol`. Returns how many links were new."""
    new_links = 0
    for article in articles:
        stmt = (
            insert(NewsArticleRow)
            .values(
                url=article.url,
                title=article.title,
                publisher=article.publisher,
                published_at=article.published_at,
                provider=article.provider,
            )
            .on_conflict_do_nothing(index_elements=[NewsArticleRow.url])
        )
        session.execute(stmt)
        article_id = session.scalars(
            select(NewsArticleRow.id).where(NewsArticleRow.url == article.url)
        ).one()
        link = (
            insert(ArticleInstrumentRow)
            .values(article_id=article_id, symbol=_key(symbol))
            .on_conflict_do_nothing(
                index_elements=[ArticleInstrumentRow.article_id, ArticleInstrumentRow.symbol]
            )
            .returning(ArticleInstrumentRow.id)
        )
        if session.execute(link).first() is not None:
            new_links += 1
    return new_links


def articles_for(
    session: Session, symbol: str, start: datetime, end: datetime, limit: int = 20
) -> list[NewsArticle]:
    """Stored articles linked to `symbol`, published in [start, end], newest first."""
    rows = session.scalars(
        select(NewsArticleRow)
        .join(ArticleInstrumentRow, ArticleInstrumentRow.article_id == NewsArticleRow.id)
        .where(
            ArticleInstrumentRow.symbol == _key(symbol),
            NewsArticleRow.published_at >= start,
            NewsArticleRow.published_at <= end,
        )
        .order_by(NewsArticleRow.published_at.desc())
        .limit(limit)
    )
    return [
        NewsArticle(
            title=r.title,
            url=r.url,
            publisher=r.publisher,
            published_at=r.published_at,
            provider=r.provider,
        )
        for r in rows
    ]
