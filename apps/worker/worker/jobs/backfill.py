"""Store recent daily closes so significance scoring has real history.

Safe to re-run: days already stored are skipped. Run with `make backfill`.
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from sqlalchemy.orm import Session

from data_sources.market_data.base import MarketDataProvider, ProviderError
from ms_db.repositories import list_instruments, save_daily_closes
from worker.jobs.overnight_capture import (
    FREE_TIER_CALLS,
    FREE_TIER_PERIOD_SECONDS,
    RateLimiter,
)

log = logging.getLogger(__name__)


@dataclass
class BackfillReport:
    """What one backfill run did, per symbol."""

    new_rows: dict[str, int] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)  # symbol -> reason

    def summary(self) -> str:
        total = sum(self.new_rows.values())
        return f"{total} new rows for {len(self.new_rows)} instruments, {len(self.failed)} failed"


def backfill_window(today: date, days: int = 45) -> tuple[date, date]:
    """The (start, end) dates to fetch. Ends yesterday: today's close isn't final."""
    if days < 1:
        raise ValueError("days must be >= 1")
    return today - timedelta(days=days), today - timedelta(days=1)


def backfill_closes(
    session: Session,
    provider: MarketDataProvider,
    start: date,
    end: date,
    *,
    source: str,
    limiter: RateLimiter | None = None,
) -> BackfillReport:
    """Fetch and store daily closes for every instrument on the watchlist."""
    report = BackfillReport()
    for instrument in list_instruments(session):
        symbol = instrument.symbol
        if limiter is not None:
            limiter.wait()
        try:
            closes = provider.daily_closes(symbol, start, end)
        except ProviderError as exc:
            report.failed[symbol] = str(exc)
            log.warning("%s: %s", symbol, exc)
            continue
        report.new_rows[symbol] = save_daily_closes(session, closes, source=source)
        session.commit()
        log.info("%s: %d new closes", symbol, report.new_rows[symbol])
    return report


def main() -> None:
    """Backfill the watchlist from Twelve Data into the configured database."""
    from data_sources.market_data.twelve_data import TwelveDataProvider
    from ms_db.session import new_session
    from worker.config import load_environment, required

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_environment()
    start, end = backfill_window(datetime.now(UTC).date())
    provider = TwelveDataProvider(required("TWELVE_DATA_API_KEY"))
    limiter = RateLimiter(FREE_TIER_CALLS, FREE_TIER_PERIOD_SECONDS)
    try:
        with new_session() as session:
            report = backfill_closes(
                session, provider, start, end, source="twelve_data", limiter=limiter
            )
    finally:
        provider.close()
    print(f"Backfill {start} to {end}: {report.summary()}")


if __name__ == "__main__":
    main()
