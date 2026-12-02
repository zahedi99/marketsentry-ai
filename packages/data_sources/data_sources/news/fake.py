"""In-memory news source for tests and evals: returns exactly the articles you give it."""

from datetime import datetime

from market_core.models import Instrument, NewsArticle


class FakeNewsProvider:
    name = "fake"

    def __init__(self) -> None:
        self._articles: dict[str, list[NewsArticle]] = {}

    def add(self, symbol: str, *articles: NewsArticle) -> None:
        self._articles.setdefault(symbol.strip().upper(), []).extend(articles)

    def articles(self, instrument: Instrument, start: datetime, end: datetime) -> list[NewsArticle]:
        found = [
            a for a in self._articles.get(instrument.symbol, []) if start <= a.published_at <= end
        ]
        return sorted(found, key=lambda a: a.published_at, reverse=True)
