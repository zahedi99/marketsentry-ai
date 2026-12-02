"""Backfill tests: in-memory fake provider, rolled-back test database."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from data_sources.market_data.base import DailyClose
from data_sources.market_data.fake import FakeMarketDataProvider
from ms_db.repositories import get_daily_closes
from worker.jobs.backfill import BackfillReport, backfill_closes, backfill_window
from worker.seed import DEFAULT_WATCHLIST, seed_watchlist

START, END = date(2026, 10, 1), date(2026, 10, 5)
SYMBOLS = [i.symbol for i in DEFAULT_WATCHLIST]


def provider_with_closes(skip: tuple[str, ...] = ()) -> FakeMarketDataProvider:
    """Five closes (1-5 October) for every watchlist symbol not skipped."""
    fake = FakeMarketDataProvider()
    for symbol in SYMBOLS:
        if symbol not in skip:
            fake.add_closes(
                DailyClose(symbol=symbol, day=START + timedelta(days=n), close=Decimal(100 + n))
                for n in range(5)
            )
    return fake


class CountingLimiter:
    def __init__(self) -> None:
        self.waits = 0

    def wait(self) -> None:
        self.waits += 1


# --- backfill_window --------------------------------------------------------------


def test_window_ends_yesterday() -> None:
    # Today's close isn't final yet, so it must never be stored.
    _, end = backfill_window(date(2026, 11, 25))

    assert end == date(2026, 11, 24)


def test_window_goes_back_45_days_by_default() -> None:
    start, _ = backfill_window(date(2026, 11, 25))

    assert start == date(2026, 10, 11)


def test_window_length_can_be_changed() -> None:
    assert backfill_window(date(2026, 11, 25), days=10) == (
        date(2026, 11, 15),
        date(2026, 11, 24),
    )


@pytest.mark.parametrize("days", [0, -1])
def test_window_rejects_non_positive_days(days: int) -> None:
    with pytest.raises(ValueError):
        backfill_window(date(2026, 11, 25), days=days)


# --- backfill_closes --------------------------------------------------------------


def test_stores_history_for_every_instrument(session: Session) -> None:
    seed_watchlist(session)

    report = backfill_closes(session, provider_with_closes(), START, END, source="test")

    assert report.new_rows == {symbol: 5 for symbol in SYMBOLS}
    assert report.failed == {}
    assert len(get_daily_closes(session, "AAPL", START, END)) == 5


def test_only_asks_for_the_given_dates(session: Session) -> None:
    seed_watchlist(session)

    report = backfill_closes(
        session, provider_with_closes(), START, date(2026, 10, 2), source="test"
    )

    assert report.new_rows["AAPL"] == 2


def test_rerun_adds_nothing(session: Session) -> None:
    seed_watchlist(session)
    backfill_closes(session, provider_with_closes(), START, END, source="test")

    report = backfill_closes(session, provider_with_closes(), START, END, source="test")

    assert report.new_rows == {symbol: 0 for symbol in SYMBOLS}


def test_one_failing_symbol_does_not_stop_the_others(session: Session) -> None:
    seed_watchlist(session)

    report = backfill_closes(
        session, provider_with_closes(skip=("NVDA",)), START, END, source="test"
    )

    assert set(report.failed) == {"NVDA"}
    assert "NVDA" not in report.new_rows
    assert len(report.new_rows) == len(SYMBOLS) - 1


def test_waits_on_the_limiter_once_per_instrument(session: Session) -> None:
    seed_watchlist(session)
    limiter = CountingLimiter()

    backfill_closes(session, provider_with_closes(), START, END, source="test", limiter=limiter)

    assert limiter.waits == len(SYMBOLS)


def test_empty_watchlist_does_nothing(session: Session) -> None:
    report = backfill_closes(session, provider_with_closes(), START, END, source="test")

    assert report == BackfillReport()


def test_summary() -> None:
    report = BackfillReport(new_rows={"A": 5, "B": 0}, failed={"C": "boom"})

    assert report.summary() == "5 new rows for 2 instruments, 1 failed"
