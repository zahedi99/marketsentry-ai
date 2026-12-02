"""Free RSS news feeds: Yahoo Finance (per ticker) and Google News (keyword search).

Neither needs an account or key (checked live, 2026-12-02). Both are public feeds
rather than official APIs, so their format can change; everything feed-specific lives
in this file. GDELT was the first choice but refused requests from this network.

Feed relevance is loose (a ticker's feed can include unrelated stories), so articles are
candidate evidence: deciding whether one explains a move is the Investigator's job.
"""

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from pydantic import ValidationError

from data_sources.news.base import NewsError
from market_core.models import AssetClass, Instrument, NewsArticle

USER_AGENT = "Mozilla/5.0 (compatible; MarketSentry portfolio project)"

# Gold has no Yahoo spot ticker in RSS: the gold futures contract is the closest match.
YAHOO_OVERRIDES = {"XAU/USD": "GC=F"}

# Better search phrases than raw names for Google News.
GOOGLE_OVERRIDES = {
    "EUR/USD": "euro dollar exchange rate",
    "GBP/USD": "pound sterling dollar",
    "BTC/USD": "bitcoin price",
    "ETH/USD": "ethereum price",
    "XAU/USD": "gold price",
    "SPY": "S&P 500",
}
NAME_NOISE = (" Inc.", " Inc", " Corporation", " Corp.", " plc", " ETF Trust")


def yahoo_ticker(instrument: Instrument) -> str:
    """Our symbol -> Yahoo's: BTC/USD -> BTC-USD, EUR/USD -> EURUSD=X, AAPL -> AAPL."""
    if instrument.symbol in YAHOO_OVERRIDES:
        return YAHOO_OVERRIDES[instrument.symbol]
    if instrument.asset_class is AssetClass.CRYPTO:
        return instrument.symbol.replace("/", "-")
    if instrument.asset_class is AssetClass.FX:
        return instrument.symbol.replace("/", "") + "=X"
    return instrument.symbol


def google_query(instrument: Instrument) -> str:
    """A search phrase: an override, or the company name without legal suffixes."""
    if instrument.symbol in GOOGLE_OVERRIDES:
        return GOOGLE_OVERRIDES[instrument.symbol]
    name = instrument.name
    for noise in NAME_NOISE:
        name = name.replace(noise, "")
    return name.strip()


def parse_rss(xml: bytes, provider: str) -> list[NewsArticle]:
    """RSS 2.0 items -> articles. Items missing a title, link or valid date are skipped."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise NewsError(f"{provider}: response is not valid RSS") from exc
    found: list[NewsArticle] = []
    for item in root.iter("item"):
        source = item.find("source")  # Google News names the publisher here
        publisher = (source.text or "").strip() if source is not None else ""
        try:
            found.append(
                NewsArticle(
                    title=" ".join((item.findtext("title") or "").split()),
                    url=(item.findtext("link") or "").strip(),
                    publisher=publisher or None,
                    published_at=parsedate_to_datetime(item.findtext("pubDate") or ""),
                    provider=provider,
                )
            )
        except (ValueError, TypeError, ValidationError):
            continue  # one malformed item shouldn't lose the rest
    return found


class _RssFeed:
    """Shared fetch + window filter; subclasses decide the URL and parameters."""

    name = "rss"

    def __init__(self, *, client: httpx.Client | None = None, timeout: float = 15.0) -> None:
        self._client = client or httpx.Client(
            timeout=timeout, follow_redirects=True, headers={"User-Agent": USER_AGENT}
        )

    def close(self) -> None:
        self._client.close()

    def _request(self, instrument: Instrument) -> tuple[str, dict[str, str]]:
        raise NotImplementedError

    def articles(self, instrument: Instrument, start: datetime, end: datetime) -> list[NewsArticle]:
        url, params = self._request(instrument)
        try:
            response = self._client.get(url, params=params)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise NewsError(f"{self.name}: request failed ({type(exc).__name__})") from exc
        found = [
            a
            for a in parse_rss(response.content, self.name)
            if start <= a.published_at.astimezone(UTC) <= end
        ]
        return sorted(found, key=lambda a: a.published_at, reverse=True)


class YahooFinanceNews(_RssFeed):
    name = "yahoo_finance"

    def _request(self, instrument: Instrument) -> tuple[str, dict[str, str]]:
        return (
            "https://feeds.finance.yahoo.com/rss/2.0/headline",
            {"s": yahoo_ticker(instrument), "region": "US", "lang": "en-US"},
        )


class GoogleNews(_RssFeed):
    name = "google_news"

    def _request(self, instrument: Instrument) -> tuple[str, dict[str, str]]:
        # when:2d keeps the feed recent; the window filter does the exact cut.
        return (
            "https://news.google.com/rss/search",
            {
                "q": f"{google_query(instrument)} when:2d",
                "hl": "en-US",
                "gl": "US",
                "ceid": "US:en",
            },
        )
