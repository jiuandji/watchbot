"""Abstract base for auction source scrapers. ТЗ FR-01…FR-04."""

from __future__ import annotations

import asyncio
import random
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

import httpx
import structlog

from ..config import get_runtime_config
from ..normalize import RawLot

log = structlog.get_logger(__name__)


class SourceError(Exception):
    """Recoverable scraping error. Pipeline will retry per ТЗ A-01."""


class SourcePermanentError(SourceError):
    """Non-recoverable (4xx, parsing broken). Skip without retry."""


class SourceScraper(ABC):
    """Each source implements discover() to yield fresh RawLot objects."""

    name: str  # must match keys in SourcesConfig
    base_url: str

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client
        self._owns_client = client is None

    async def __aenter__(self) -> SourceScraper:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(30.0, connect=10.0),
                follow_redirects=True,
                headers={"User-Agent": self._pick_user_agent()},
            )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("Scraper used outside async context manager")
        return self._client

    def _pick_user_agent(self) -> str:
        agents = get_runtime_config().scraping.user_agents
        return random.choice(agents) if agents else "watchbot/0.1"

    async def _polite_delay(self) -> None:
        low, high = get_runtime_config().scraping.request_delay_seconds
        await asyncio.sleep(random.uniform(low, high))

    async def fetch(self, url: str) -> httpx.Response:
        """Single HTTP GET with polite delay. Caller handles retries."""
        await self._polite_delay()
        try:
            response = await self.client.get(url)
        except httpx.TimeoutException as e:
            raise SourceError(f"{self.name}: timeout fetching {url}") from e
        except httpx.HTTPError as e:
            raise SourceError(f"{self.name}: transport error {e}") from e

        if 500 <= response.status_code < 600:
            raise SourceError(f"{self.name}: HTTP {response.status_code} for {url}")
        if 400 <= response.status_code < 500:
            raise SourcePermanentError(f"{self.name}: HTTP {response.status_code} for {url}")
        return response

    @abstractmethod
    def discover(self) -> AsyncIterator[RawLot]:
        """Yield RawLot objects for lots currently listed on the source."""
        ...
