"""Catawiki scraper. T-200.

Source notes:
- Cloudflare-protected → curl_cffi with chrome131 impersonation (same as watchcollecting).
- Individual lot listing pages (/en/c/43-watches) load lots client-side via GraphQL,
  so we use the public search endpoint `/en/s?q=<brand>` — its SSR'd
  `__NEXT_DATA__` returns 24 lots per query with every field we need except
  seller country. We then fetch each new lot's `/en/l/<id>-<slug>` page to
  pull `sellerInfo.address.country.shortCode` + the specifications map.
- Bootstrap pattern (same as watchcollecting): on the very first run we seed
  ghost `Lot` rows (`notified=True, ignored=True`) for everything currently
  visible so the owner isn't flooded with the back-catalog. Only lots that
  appear AFTER this snapshot trigger a detail fetch + notification.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import structlog
from curl_cffi.requests import AsyncSession, Response
from sqlalchemy import select

from ..config import get_filters_config
from ..db import session_scope
from ..models import Lot, Setting
from ..normalize import RawLot
from .base import SourceError, SourcePermanentError, SourceScraper

log = structlog.get_logger(__name__)

_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)
_BOOTSTRAP_KEY = "catawiki:bootstrapped"
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def _extract_next_data(html: str) -> dict[str, Any] | None:
    m = _NEXT_DATA_RE.search(html)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def _parse_year(value: str | None) -> int | None:
    if not value:
        return None
    m = _YEAR_RE.search(value)
    return int(m.group(0)) if m else None


def _parse_lot_detail(url: str, source_lot_id: str, html: str) -> RawLot | None:
    """Extract a RawLot from a /en/l/<id>-<slug> page's __NEXT_DATA__."""
    data = _extract_next_data(html)
    if data is None:
        return None
    try:
        page_props = data["props"]["pageProps"]
        ldd = page_props["lotDetailsData"]
    except (KeyError, TypeError):
        return None

    if ldd.get("isClosed") or not ldd.get("open", True):
        return None

    specs = {sp.get("name"): sp.get("value") for sp in (ldd.get("specifications") or [])}
    model = specs.get("Model") or None
    reference = specs.get("Reference number") or None
    year = _parse_year(specs.get("Year")) or _parse_year(specs.get("Period"))

    seller_info = ldd.get("sellerInfo") or {}
    address = seller_info.get("address") or {}
    country_blob = address.get("country") or {}
    country_code = (country_blob.get("shortCode") or "").upper() or None

    title = ldd.get("lotTitle") or ldd.get("title") or source_lot_id
    subtitle = ldd.get("lotSubtitle") or None
    description_parts = [p for p in (subtitle, ldd.get("description")) if p]
    description = "\n\n".join(description_parts) or None

    # Images
    images: list[str] = []
    for img in ldd.get("images") or []:
        for key in ("large", "medium", "id"):
            if isinstance(img, dict) and img.get(key):
                images.append(str(img[key]))
                break

    # Current bid — localizedCurrentBidAmount has shape like
    # {"EUR": 4000, "USD": ...} in the biddingBlockResponse.
    bid_block = page_props.get("biddingBlockResponse") or {}
    current_bid: float | None = None
    currency: str | None = None
    local_bid = bid_block.get("localizedCurrentBidAmount")
    if isinstance(local_bid, dict):
        # Prefer EUR, fall back to any entry.
        for cur in ("EUR", "USD", "GBP", "CHF"):
            val = local_bid.get(cur)
            if val:
                try:
                    current_bid = float(val)
                    currency = cur
                    break
                except (TypeError, ValueError):
                    continue
        if current_bid is None and local_bid:
            cur, val = next(iter(local_bid.items()))
            try:
                current_bid = float(val)
                currency = str(cur).upper()
            except (TypeError, ValueError):
                current_bid = None

    # End time: auction.closeAt preferred, else biddingEndTime (ms epoch).
    auction_blob = page_props.get("auction") or {}
    end_at: str | None = None
    close_at = auction_blob.get("closeAt")
    if isinstance(close_at, str) and close_at:
        end_at = close_at
    else:
        be = bid_block.get("biddingEndTime")
        if isinstance(be, int | float) and be > 0:
            # ms-epoch → ISO
            end_at = datetime.utcfromtimestamp(be / 1000.0).strftime("%Y-%m-%dT%H:%M:%SZ")

    # raw_json: keep a minimal digest, not the whole 300KB blob.
    raw_digest = {
        "specs": specs,
        "sellerCountry": country_code,
        "closeAt": close_at,
        "bid": local_bid,
        "sellerScore": (seller_info.get("score") or {}).get("score"),
    }

    return RawLot(
        source="catawiki",
        source_lot_id=source_lot_id,
        url=url,
        title=str(title),
        raw_json=json.dumps(raw_digest, ensure_ascii=False),
        description=description,
        model=model,
        reference=reference,
        year=year,
        seller_country_raw=country_code,
        seller_city=None,
        estimate_low=None,
        estimate_high=None,
        current_bid=current_bid,
        currency=currency,
        images=images,
        auction_end_at=end_at,
    )


class CatawikiScraper(SourceScraper):
    name = "catawiki"
    base_url = "https://www.catawiki.com"

    def __init__(self) -> None:
        super().__init__()
        self._session: AsyncSession[Response] | None = None

    async def __aenter__(self) -> CatawikiScraper:
        self._session = AsyncSession(impersonate="chrome131", timeout=30)
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _get_text(self, url: str) -> str:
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
        return str(response.text)

    async def _search_brand(self, brand: str) -> list[dict[str, Any]]:
        """Return the list of lot dicts from /en/s?q=<brand>."""
        from urllib.parse import quote

        url = f"{self.base_url}/en/s?q={quote(brand)}"
        try:
            html = await self._get_text(url)
        except SourcePermanentError as e:
            log.warning("catawiki.search_permanent", brand=brand, error=str(e))
            return []
        data = _extract_next_data(html)
        if data is None:
            return []
        try:
            lots = data["props"]["pageProps"]["searchLots"]["lots"]
        except (KeyError, TypeError):
            return []
        return list(lots) if isinstance(lots, list) else []

    async def discover(self) -> AsyncIterator[RawLot]:
        brands = get_filters_config().whitelist_brands
        if not brands:
            log.info("catawiki.no_brands_configured")
            return

        # Collect candidates across all whitelist brands, dedup by lot id.
        candidates: dict[str, str] = {}  # source_lot_id → url
        for brand in brands:
            lots = await self._search_brand(brand)
            for lot in lots:
                lot_id = lot.get("id")
                url = lot.get("url")
                if not lot_id or not url:
                    continue
                candidates[str(lot_id)] = str(url)
        log.info("catawiki.search_collected", brands=len(brands), candidates=len(candidates))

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
            "catawiki.new_candidates",
            total=len(candidates),
            seen=len(seen),
            new=len(new_ids),
        )

        for lot_id in new_ids:
            url = candidates[lot_id]
            try:
                page = await self._get_text(url)
            except SourcePermanentError as e:
                log.warning("catawiki.skip_permanent", lot_id=lot_id, error=str(e))
                continue
            except SourceError as e:
                log.warning("catawiki.fetch_error", lot_id=lot_id, error=str(e))
                continue

            parsed = _parse_lot_detail(url, lot_id, page)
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
            for lot_id, url in candidates.items():
                if lot_id in existing:
                    continue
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
                inserted += 1
            session.add(
                Setting(
                    key=_BOOTSTRAP_KEY,
                    value=now.isoformat(),
                    updated_at=now,
                )
            )
        log.info("catawiki.bootstrap_seeded", inserted=inserted)

    def _mark_seen(self, lot_id: str, url: str) -> None:
        """Record a closed/sold/unparseable lot so we don't re-fetch it."""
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


__all__: list[Any] = ["CatawikiScraper"]
