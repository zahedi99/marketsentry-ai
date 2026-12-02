"""News capture: store headlines for every watchlist instrument from the free RSS feeds.

Run with `make news` (last 24 hours). The scheduler also runs it for the night's window
just before writing the morning briefing. Feeds are free but shared, so requests are
spaced out politely.
"""

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.orm import Session

from data_sources.news.base import NewsError, NewsProvider
from ms_db.repositories import list_instruments, save_articles

log = logging.getLogger(__name__)

PAUSE_SECONDS = 1.0  # between feed requests


@dataclass
class NewsReport:
    new_links: dict[str, int] = field(default_factory=dict)  # symbol -> new articles linked
    failed: dict[str, str] = field(default_factory=dict)  # "symbol/provider" -> reason

    def summary(self) -> str:
        total = sum(self.new_links.values())
        return (
            f"{total} new articles for {len(self.new_links)} instruments, "
            f"{len(self.failed)} feed errors"
        )


def capture_news(
    session: Session,
    providers: Sequence[NewsProvider],
    start: datetime,
    end: datetime,
    *,
    pause: float = PAUSE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> NewsReport:
    """Fetch and store articles published in [start, end] for every instrument."""
    report = NewsReport()
    for instrument in list_instruments(session):
        symbol = instrument.symbol
        report.new_links.setdefault(symbol, 0)
        for provider in providers:
            sleep(pause)
            try:
                articles = provider.articles(instrument, start, end)
            except NewsError as exc:
                report.failed[f"{symbol}/{provider.name}"] = str(exc)
                log.warning("%s via %s: %s", symbol, provider.name, exc)
                continue
            report.new_links[symbol] += save_articles(session, symbol, articles)
        session.commit()
        log.info("%s: %d new articles", symbol, report.new_links[symbol])
    return report


def default_providers() -> list[NewsProvider]:
    from data_sources.news.rss import GoogleNews, YahooFinanceNews

    return [YahooFinanceNews(), GoogleNews()]


def main() -> None:
    import argparse
    from datetime import UTC, timedelta

    from ms_db.session import new_session
    from worker.config import load_environment

    parser = argparse.ArgumentParser(description="Store recent headlines for the watchlist.")
    parser.add_argument("--hours", type=float, default=24.0, help="look back this many hours")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_environment()
    end = datetime.now(UTC)
    start = end - timedelta(hours=args.hours)
    with new_session() as session:
        report = capture_news(session, default_providers(), start, end)
    for key, reason in report.failed.items():
        print(f"FAILED {key}: {reason}")
    print(f"News {start:%Y-%m-%d %H:%M} to {end:%H:%M} UTC: {report.summary()}")


if __name__ == "__main__":
    main()
