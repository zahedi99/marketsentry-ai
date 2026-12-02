"""The data-only briefing: what moved while the user slept, built purely from stored data.

This is also the fallback the architecture requires: if the AI agents fail, the user
still gets this. Every number comes from the database; the text only arranges them.
No causes are claimed here.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field

from market_core.analytics import compute_move
from market_core.models import Instrument, Move, NewsArticle, PriceSnapshot, StrictModel
from market_core.significance import Level, Sensitivity, Significance, score_move

# A price older than this, measured from bedtime, is too old to describe "last night".
# Four days covers a long weekend, when stock markets don't trade.
MAX_PRICE_AGE = timedelta(days=4)


class ItemStatus(StrEnum):
    MOVED = "moved"  # prices before and after the window: a move was measured
    UNCHANGED = "unchanged"  # same quote at both ends (e.g. market closed all night)
    NO_DATA = "no_data"  # a price is missing at one end, so nothing can be said


class BriefingItem(StrictModel):
    symbol: str
    name: str
    status: ItemStatus
    move: Move | None = None
    significance: Significance | None = None
    note: str = ""
    headlines: list[NewsArticle] = Field(
        default_factory=list
    )  # published during the night; context, not causes


class Briefing(StrictModel):
    window_start: AwareDatetime
    window_end: AwareDatetime
    generated_at: AwareDatetime
    sensitivity: Sensitivity
    items: list[BriefingItem]

    def by_level(self, level: Level) -> list[BriefingItem]:
        """Moved items at this significance level, largest score first."""
        found = [
            i for i in self.items if i.significance is not None and i.significance.level is level
        ]
        return sorted(found, key=lambda i: _score_for_sorting(i), reverse=True)

    def with_status(self, status: ItemStatus) -> list[BriefingItem]:
        return [i for i in self.items if i.status is status]


def _score_for_sorting(item: BriefingItem) -> Decimal:
    if item.significance is None:
        return Decimal(0)
    if item.significance.score is None:  # flat history: treat as the most unusual
        return Decimal("Infinity")
    return item.significance.score


def build_briefing(
    instruments: Sequence[Instrument],
    *,
    window_start: datetime,
    window_end: datetime,
    start_prices: Mapping[str, PriceSnapshot | None],
    end_prices: Mapping[str, PriceSnapshot | None],
    typical_moves: Mapping[str, Decimal | None],
    generated_at: datetime,
    sensitivity: Sensitivity = Sensitivity.NORMAL,
    headlines: Mapping[str, Sequence[NewsArticle]] | None = None,
    max_headlines: int = 3,
) -> Briefing:
    """Turn bedtime and wake-up prices into scored moves, one item per instrument.

    start_prices: the last stored price at or before window_start, per symbol.
    end_prices:   the last stored price at or before window_end, per symbol.
    typical_moves: from typical_move() over recent daily closes (None = not enough).
    headlines: articles published during the window, per symbol, newest first.
    """
    headlines = headlines or {}
    items: list[BriefingItem] = []
    for inst in instruments:
        start = start_prices.get(inst.symbol)
        end = end_prices.get(inst.symbol)

        problem = None
        if start is None or end is None:
            problem = f"no stored price at {'bedtime' if start is None else 'wake-up'}"
        elif window_start - start.observed_at > MAX_PRICE_AGE:
            problem = f"latest stored price is from {start.observed_at:%d %b}, too old to compare"
        if problem is not None or start is None or end is None:
            items.append(
                BriefingItem(
                    symbol=inst.symbol,
                    name=inst.name,
                    status=ItemStatus.NO_DATA,
                    note=problem or "no stored price",
                )
            )
            continue

        if end.observed_at <= start.observed_at:
            # Nothing newer was quoted during the night: typically a closed market.
            items.append(
                BriefingItem(
                    symbol=inst.symbol,
                    name=inst.name,
                    status=ItemStatus.UNCHANGED,
                    note=f"no new quote overnight (last quoted {start.observed_at:%a %H:%M} UTC)",
                )
            )
            continue

        move = compute_move(start, end)
        significance = score_move(
            move, typical_moves.get(inst.symbol), inst.asset_class, sensitivity
        )
        items.append(
            BriefingItem(
                symbol=inst.symbol,
                name=inst.name,
                status=ItemStatus.MOVED,
                move=move,
                significance=significance,
                headlines=list(headlines.get(inst.symbol, []))[:max_headlines],
            )
        )

    return Briefing(
        window_start=window_start,
        window_end=window_end,
        generated_at=generated_at,
        sensitivity=sensitivity,
        items=items,
    )


def _price(value: Decimal) -> str:
    """Readable price: thousands separators, no storage padding, at least 2 decimals."""
    trimmed = value.normalize()
    decimals = max(2, -trimmed.as_tuple().exponent)  # type: ignore[operator]
    return f"{value:,.{decimals}f}"


def render_text(briefing: Briefing, tz: ZoneInfo) -> str:
    """The briefing as plain text (email body, terminal, stored copy)."""
    start = briefing.window_start.astimezone(tz)
    end = briefing.window_end.astimezone(tz)
    lines = [
        f"MarketSentry: night of {start:%a %d %b} ({start:%H:%M}-{end:%H:%M} {tz.key})",
        "",
    ]

    for level, title in ((Level.MAJOR, "Major moves"), (Level.NOTABLE, "Notable moves")):
        found = briefing.by_level(level)
        if not found:
            continue
        lines.append(title)
        for item in found:
            assert item.move is not None and item.significance is not None
            m = item.move
            lines.append(
                f"  {item.symbol:<8} {m.change_pct:>+7.2f}%   "
                f"{_price(m.start_price)} -> {_price(m.end_price)}"
            )
            lines.append(f"           {item.significance.reason}")
            for article in item.headlines:
                when = article.published_at.astimezone(tz)
                by = f"{article.publisher}: " if article.publisher else ""
                lines.append(f"           - {when:%H:%M} {by}{article.title}")
                lines.append(f"             {article.url}")
        lines.append("")

    moved = briefing.with_status(ItemStatus.MOVED)
    if not moved:
        lines += ["No overnight moves could be measured: see the notes below.", ""]
    elif not briefing.by_level(Level.MAJOR) and not briefing.by_level(Level.NOTABLE):
        lines += ["A quiet night: no move stood out against its usual range.", ""]

    quiet = briefing.by_level(Level.NONE)
    if quiet:
        parts = [f"{i.symbol} {i.move.change_pct:+.2f}%" for i in quiet if i.move]
        lines += ["Within normal range: " + ", ".join(parts), ""]

    unchanged = briefing.with_status(ItemStatus.UNCHANGED)
    if unchanged:
        names = ", ".join(i.symbol for i in unchanged)
        lines += [f"No trading overnight: {names}", ""]

    missing = briefing.with_status(ItemStatus.NO_DATA)
    if missing:
        lines.append("Missing data:")
        lines += [f"  {i.symbol}: {i.note}" for i in missing]
        lines.append("")

    lines.append(
        "Prices come from stored market data; moves are compared with each "
        "instrument's usual daily range. Headlines are shown for context only: this "
        "data-only briefing does not claim they caused any move."
    )
    return "\n".join(lines)
