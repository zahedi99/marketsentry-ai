"""News contract: any source that can list articles about an instrument in a time window."""

from datetime import datetime
from typing import Protocol, runtime_checkable

from market_core.models import Instrument, NewsArticle


class NewsError(Exception):
    """A news source failed (network, bad response)."""


@runtime_checkable
class NewsProvider(Protocol):
    name: str

    def articles(self, instrument: Instrument, start: datetime, end: datetime) -> list[NewsArticle]:
        """Articles about `instrument` published between start and end (inclusive), newest first."""
        ...
