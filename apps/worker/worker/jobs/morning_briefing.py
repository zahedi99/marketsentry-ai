"""Morning briefing job: build last night's data-only briefing, store it, print it.

Run with `make briefing` (last night) or `make briefing night=2026-12-01`.
The scheduler also runs it automatically when the sleep window ends.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from market_core.briefing import Briefing, build_briefing, render_text
from market_core.models import NewsArticle, PriceSnapshot
from market_core.sessions import sleep_window_utc
from market_core.significance import Sensitivity, typical_move
from ms_db.repositories import (
    articles_for,
    get_daily_closes,
    list_instruments,
    price_at_or_before,
    save_briefing,
)

log = logging.getLogger(__name__)

HISTORY_DAYS = 45  # daily closes used for each instrument's typical move


def last_night(now: datetime, sleep: clock_time, wake: clock_time, tz: str) -> date:
    """The most recent night whose sleep window has already ended."""
    local_today = now.astimezone(ZoneInfo(tz)).date()
    for night in (local_today, local_today - timedelta(days=1), local_today - timedelta(days=2)):
        _, end = sleep_window_utc(night, sleep, wake, tz)
        if end <= now:
            return night
    raise ValueError("no completed sleep window in the last two days")


def generate_briefing(
    session: Session,
    night: date,
    sleep: clock_time,
    wake: clock_time,
    tz: str,
    sensitivity: Sensitivity = Sensitivity.NORMAL,
) -> tuple[Briefing, str]:
    """Build, store (not commit) and return one night's briefing and its text."""
    window_start, window_end = sleep_window_utc(night, sleep, wake, tz)
    instruments = list_instruments(session)

    start_prices: dict[str, PriceSnapshot | None] = {}
    end_prices: dict[str, PriceSnapshot | None] = {}
    typical: dict[str, Decimal | None] = {}
    headlines: dict[str, list[NewsArticle]] = {}
    history_end = window_start.date() - timedelta(days=1)  # only closes before the night
    for inst in instruments:
        start_prices[inst.symbol] = price_at_or_before(session, inst.symbol, window_start)
        end_prices[inst.symbol] = price_at_or_before(session, inst.symbol, window_end)
        closes = get_daily_closes(
            session, inst.symbol, history_end - timedelta(days=HISTORY_DAYS), history_end
        )
        typical[inst.symbol] = typical_move([c.close for c in closes])
        headlines[inst.symbol] = articles_for(session, inst.symbol, window_start, window_end)

    briefing = build_briefing(
        instruments,
        window_start=window_start,
        window_end=window_end,
        start_prices=start_prices,
        end_prices=end_prices,
        typical_moves=typical,
        generated_at=datetime.now(UTC),
        sensitivity=sensitivity,
        headlines=headlines,
    )
    text = render_text(briefing, ZoneInfo(tz))
    save_briefing(
        session,
        night=night,
        kind="data_only",
        window_start=window_start,
        window_end=window_end,
        body=text,
        payload=briefing.model_dump(mode="json"),
    )
    return briefing, text


def main() -> None:
    import argparse

    from ms_db.session import new_session
    from worker.config import load_environment, optional

    parser = argparse.ArgumentParser(description="Build and store a data-only briefing.")
    parser.add_argument("--night", type=date.fromisoformat, help="YYYY-MM-DD (default: last night)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_environment()
    tz = optional("USER_TIMEZONE", "Europe/London")
    sleep = clock_time.fromisoformat(optional("SLEEP_START", "23:00"))
    wake = clock_time.fromisoformat(optional("WAKE_TIME", "07:00"))
    sensitivity = Sensitivity(optional("SENSITIVITY", "normal"))
    night = args.night or last_night(datetime.now(UTC), sleep, wake, tz)

    with new_session() as session:
        _, text = generate_briefing(session, night, sleep, wake, tz, sensitivity)
        session.commit()
    print(text)


if __name__ == "__main__":
    main()
