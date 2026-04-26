"""Escrapalia scraper. T-400.

Source notes:
- SPA with no SSR: /es/lote/<hash> pages are empty shells. All data comes from
  `https://api.escrapalia.com/` (the `serviceUrl` published by /api/v1/config).
- Anonymous access works: neither listing nor detail endpoints require auth.
- Listing: `GET /api/web/batch?searchText=<brand>&isFinished=false&pageSize=50`
  returns `{count, data: [...]}`. Paging via `skip` (not `pageIndex`). We only
  iterate whitelist brands — total catalogue is 140k+ non-watch items.
- Detail: `GET /api/web/batch/detail?id=<uuid>` returns the full object
  including `carrousel[].url` images and `description` HTML.
- Currency: integer `currencyType` — 0 = EUR, 1 = INR (per main-client.js).
- Bootstrap pattern: same as catawiki/watchcollecting — seed ghost rows on
  first run so the owner isn't flooded with the existing active set.
- Note: Escrapalia sells seized/confiscated goods with no papers; message
  templates already flag this via `⚠️ конфискат, без бумаг`.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import structlog
from curl_cffi.requests import AsyncSession, Response
from sqlalchemy import select

from ..config import get_filters_config
from ..db import session_scope
from ..models import Lot, Setting
from ..normalize import RawLot
from .base import SourceError, SourcePermanentError, SourceScraper

log = structlog.get_logger(__name__)

_BOOTSTRAP_KEY = "escrapalia:bootstrapped"
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# Escrapalia's integer currencyType → ISO-4217 code.
_CURRENCY_MAP = {0: "EUR", 1: "INR"}


def _parse_year(value: str | None) -> int | None:
    if not value:
        return None
    m = _YEAR_RE.search(value)
    return int(m.group(0)) if m else None


def _clean_html(text: str | None) -> str | None:
    if not text:
        return None
    stripped = _HTML_TAG_RE.sub(" ", text)
    collapsed = _WS_RE.sub(" ", stripped).strip()
    return collapsed or None


def _lot_web_url(hash_slug: str) -> str:
    return f"https://www.escrapalia.com/es/lote/{hash_slug}"


def _parse_detail(detail: dict[str, Any]) -> RawLot | None:
    """Build a RawLot from a /api/web/batch/detail response."""
    if not detail.get("isAuctionActive"):
        return None

    lot_id = detail.get("id")
    hash_slug = detail.get("hash")
    name = detail.get("name")
    if not lot_id or not hash_slug or not name:
        return None

    description = _clean_html(detail.get("description"))
    year = _parse_year(name) or _parse_year(detail.get("description"))

    location = detail.get("location") or {}
    country_code = (location.get("countryISO2") or "").upper() or None
    city = location.get("city") or None

    last_bid = detail.get("lastBid")
    current_bid: float | None = None
    if isinstance(last_bid, int | float) and last_bid > 0:
        current_bid = float(last_bid)
    currency = _CURRENCY_MAP.get(detail.get("currencyType") or 0, "EUR")

    images: list[str] = []
    for pic in detail.get("carrousel") or []:
        if isinstance(pic, dict) and pic.get("url"):
            images.append(str(pic["url"]))

    end_at = detail.get("endDate")
    end_at_str = end_at if isinstance(end_at, str) and end_at else None

    raw_digest = {
        "id": lot_id,
        "hash": hash_slug,
        "batchReference": detail.get("batchReference"),
        "categoryName": detail.get("categoryName"),
        "location": location,
        "lastBid": last_bid,
        "bidCount": detail.get("bidCount"),
        "endDate": end_at,
        "eventHash": detail.get("eventHash"),
    }

    return RawLot(
        source="escrapalia",
        source_lot_id=str(lot_id),
        url=_lot_web_url(hash_slug),
        title=str(name),
        raw_json=json.dumps(raw_digest, ensure_ascii=False),
        description=description,
        model=None,
        reference=detail.get("batchReference") or None,
        year=year,
        seller_country_raw=country_code,
        seller_city=city,
        estimate_low=None,
        estimate_high=None,
        current_bid=current_bid,
        currency=currency if current_bid is not None else None,
        images=images,
        auction_end_at=end_at_str,
    )


class EscrapaliaScraper(SourceScraper):
    name = "escrapalia"
    base_url = "https://www.escrapalia.com"
    api_url = "https://api.escrapalia.com"

    def __init__(self) -> None:
        super().__init__()
        self._session: AsyncSession[Response] | None = None

    async def __aenter__(self) -> EscrapaliaScraper:
        self._session = AsyncSession(impersonate="chrome131", timeout=30)
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _get_json(self, url: str) -> Any:
        if self._session is None:
            raise RuntimeError("Scraper used outside async context manager")
        await self._polite_delay()
        try:
            response = await self._session.get(url, allow_redirects=True)
        except Exception as e:
            raise SourceError(f"{self.name}: transport error: {e}") from e

        if 500 <= response.status_code < 600:
            raise SourceError(f"{self.name}: HTTP {response.status_code} for {url}")
        if 400 <= response.status_code < 500:
            raise SourcePermanentError(f"{self.name}: HTTP {response.status_code} for {url}")
        try:
            return json.loads(response.text)
        except ValueError as e:
            raise SourcePermanentError(f"{self.name}: invalid JSON from {url}: {e}") from e

    async def _search_brand(self, brand: str) -> list[dict[str, Any]]:
        """Return active batches matching `brand` in the name/description."""
        url = (
            f"{self.api_url}/api/web/batch"
            f"?searchText={quote(brand)}&isFinished=false&pageSize=50"
        )
        try:
            payload = await self._get_json(url)
        except SourcePermanentError as e:
            log.warning("escrapalia.search_permanent", brand=brand, error=str(e))
            return []
        if not isinstance(payload, dict):
            return []
        data = payload.get("data") or []
        return [b for b in data if isinstance(b, dict) and b.get("isAuctionActive")]

    async def _fetch_detail(self, lot_id: str) -> dict[str, Any] | None:
        url = f"{self.api_url}/api/web/batch/detail?id={quote(lot_id)}"
        try:
            payload = await self._get_json(url)
        except SourcePermanentError as e:
            log.warning("escrapalia.detail_permanent", lot_id=lot_id, error=str(e))
            return None
        return payload if isinstance(payload, dict) else None

    async def discover(self) -> AsyncIterator[RawLot]:
        brands = get_filters_config().whitelist_brands
        if not brands:
            log.info("escrapalia.no_brands_configured")
            return

        candidates: dict[str, str] = {}  # id → hash slug
        for brand in brands:
            for batch in await self._search_brand(brand):
                bid = batch.get("id")
                bhash = batch.get("hash")
                if bid and bhash:
                    candidates[str(bid)] = str(bhash)
        log.info(
            "escrapalia.search_collected",
            brands=len(brands),
            candidates=len(candidates),
        )

        if not candidates:
            return

        with session_scope() as session:
            seen = set(
                session.execute(select(Lot.source_lot_id).where(Lot.source == self.name))
                .scalars()
                .all()
            )
            bootstrap_done = session.get(Setting, _BOOTSTRAP_KEY) is not None

        if not bootstrap_done:
            self._bootstrap_seed(candidates)
            return

        new_ids = [lid for lid in candidates if lid not in seen]
        log.info(
            "escrapalia.new_candidates",
            total=len(candidates),
            seen=len(seen),
            new=len(new_ids),
        )

        for lot_id in new_ids:
            hash_slug = candidates[lot_id]
            url = _lot_web_url(hash_slug)
            detail = await self._fetch_detail(lot_id)
            if detail is None:
                self._mark_seen(lot_id, url)
                continue
            parsed = _parse_detail(detail)
            if parsed is None:
                self._mark_seen(lot_id, url)
                continue
            yield parsed

    def _bootstrap_seed(self, candidates: dict[str, str]) -> None:
        now = datetime.now(UTC).replace(tzinfo=None)
        inserted = 0
        with session_scope() as session:
            existing = set(
                session.execute(select(Lot.source_lot_id).where(Lot.source == self.name))
                .scalars()
                .all()
            )
            for lot_id, hash_slug in candidates.items():
                if lot_id in existing:
                    continue
                session.add(
                    Lot(
                        source=self.name,
                        source_lot_id=lot_id,
                        url=_lot_web_url(hash_slug),
                        title=lot_id,
                        raw_json="{}",
                        first_seen_at=now,
                        last_checked_at=now,
                        notified=True,
                        ignored=True,
                    )
                )
                inserted += 1
            session.add(
                Setting(
                    key=_BOOTSTRAP_KEY,
                    value=now.isoformat(),
                    updated_at=now,
                )
            )
        log.info("escrapalia.bootstrap_seeded", inserted=inserted)

    def _mark_seen(self, lot_id: str, url: str) -> None:
        """Record a closed / unparseable lot so we don't re-fetch it."""
        now = datetime.now(UTC).replace(tzinfo=None)
        with session_scope() as session:
            existing = session.execute(
                select(Lot).where(Lot.source == self.name, Lot.source_lot_id == lot_id)
            ).scalar_one_or_none()
            if existing is not None:
                existing.last_checked_at = now
                return
            session.add(
                Lot(
                    source=self.name,
                    source_lot_id=lot_id,
                    url=url,
                    title=lot_id,
                    raw_json="{}",
                    first_seen_at=now,
                    last_checked_at=now,
                    notified=True,
                    ignored=True,
                )
            )


__all__: list[Any] = ["EscrapaliaScraper"]
