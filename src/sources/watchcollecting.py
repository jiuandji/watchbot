"""WatchCollecting.com scraper. T-300.

Source notes:
- Cloudflare managed challenge blocks plain httpx → use curl_cffi with chrome131
  impersonation so TLS/HTTP2 fingerprint matches a real Chrome.
- `/sitemap.xml` enumerates every lot slug under `/for-sale/<slug>` (~6k URLs).
  Each detail page is SSR'd with every field we need as `data-auction-*`
  attributes on a single container — no JS execution required to read them.
- Live-vs-sold split: a non-empty `data-auction-date-sold` means the lot is
  closed; `data-auction-stage=live|comingsoon` is the active window.
"""

from __future__ import annotations

import html as html_module
import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import structlog
from curl_cffi.requests import AsyncSession, Response
from sqlalchemy import select

from ..db import session_scope
from ..models import Lot, Setting
from ..normalize import RawLot
from .base import SourceError, SourcePermanentError, SourceScraper

log = structlog.get_logger(__name__)

_DATA_ATTR_RE = re.compile(r'data-auction-([a-zA-Z0-9_-]+)="([^"]*)"')
_SITEMAP_LOC_RE = re.compile(r"<loc>\s*(https?://[^<\s]+/for-sale/[^<\s]+)\s*</loc>")
_BOOTSTRAP_KEY = "watchcollecting:bootstrapped"


def _parse_stage_end(value: str | None) -> str | None:
    """`data-auction-stage-end` ships as 'YYYY-MM-DD HH:MM:SS' in UTC."""
    if not value:
        return None
    value = value.strip()
    if not value:
        return None
    return value.replace(" ", "T") + "Z"


def _parse_year(value: str | None) -> int | None:
    if not value:
        return None
    m = re.search(r"\b(19|20)\d{2}\b", value)
    return int(m.group(0)) if m else None


def _parse_lot(url: str, slug: str, html: str) -> RawLot | None:
    """Extract a RawLot from an SSR'd /for-sale page. Returns None for closed/non-live lots."""
    attrs = dict(_DATA_ATTR_RE.findall(html))
    if not attrs.get("id"):
        return None

    # Reject anything already closed or not in a biddable window.
    if (attrs.get("date-sold") or "").strip():
        return None
    if (attrs.get("priceSold") or "").strip():
        return None
    stage = (attrs.get("stage") or "").strip().lower()
    if stage not in ("live", "comingsoon", "coming-soon"):
        return None

    raw_title = html_module.unescape(attrs.get("title") or slug)
    brand = html_module.unescape(attrs.get("make") or "").strip() or None
    model = html_module.unescape(attrs.get("model") or "").strip() or None
    model_year_str = attrs.get("modelyear")
    year = _parse_year(model_year_str)

    country_code = (attrs.get("country-code") or "").strip().upper() or None
    city = html_module.unescape(attrs.get("area-name") or "").strip() or None

    current_bid_str = (attrs.get("current-bid") or "").strip()
    current_bid: float | None = None
    if current_bid_str:
        try:
            current_bid = float(current_bid_str)
        except ValueError:
            current_bid = None

    currency = (attrs.get("currency-code") or "").strip().upper() or None
    image_url = (attrs.get("main-img-url") or "").strip() or None
    images = [image_url] if image_url else []

    # Build a display title if the bare attr is missing brand info.
    title = raw_title
    if brand and brand.lower() not in title.lower():
        title = f"{brand} {title}".strip()

    return RawLot(
        source="watchcollecting",
        source_lot_id=str(attrs["id"]),
        url=url,
        title=title,
        raw_json=json.dumps(attrs, ensure_ascii=False),
        description=None,
        model=model,
        reference=None,
        year=year,
        seller_country_raw=country_code,
        seller_city=city,
        estimate_low=None,
        estimate_high=None,
        current_bid=current_bid,
        currency=currency,
        images=images,
        auction_end_at=_parse_stage_end(attrs.get("stage-end")),
    )


class WatchCollectingScraper(SourceScraper):
    name = "watchcollecting"
    base_url = "https://www.watchcollecting.com"
    sitemap_url = f"{base_url}/sitemap.xml"

    def __init__(self) -> None:
        super().__init__()
        self._session: AsyncSession[Response] | None = None

    async def __aenter__(self) -> WatchCollectingScraper:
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
        except Exception as e:  # curl_cffi surfaces a mix of curl/transport errors
            raise SourceError(f"{self.name}: transport error: {e}") from e

        if 500 <= response.status_code < 600:
            raise SourceError(f"{self.name}: HTTP {response.status_code} for {url}")
        if 400 <= response.status_code < 500:
            raise SourcePermanentError(f"{self.name}: HTTP {response.status_code} for {url}")
        return str(response.text)

    async def discover(self) -> AsyncIterator[RawLot]:
        sitemap = await self._get_text(self.sitemap_url)
        urls = _SITEMAP_LOC_RE.findall(sitemap)
        log.info("watchcollecting.sitemap_fetched", urls=len(urls))
        if not urls:
            return

        url_by_slug: dict[str, str] = {}
        for u in urls:
            slug = u.rstrip("/").rsplit("/", 1)[-1]
            if slug:
                url_by_slug[slug] = u

        with session_scope() as session:
            seen_slugs = set(
                session.execute(select(Lot.source_lot_id).where(Lot.source == self.name))
                .scalars()
                .all()
            )
            bootstrap_done = session.get(Setting, _BOOTSTRAP_KEY) is not None

        if not bootstrap_done:
            # First run: seed ghost rows for the entire sitemap snapshot so we don't
            # flood the owner with ~6k back-catalog items. Only truly-new slugs that
            # appear AFTER this point will be fetched on subsequent polls.
            await self._bootstrap_seed(url_by_slug)
            return

        new_slugs = [slug for slug in url_by_slug if slug not in seen_slugs]
        log.info(
            "watchcollecting.new_candidates",
            total=len(url_by_slug),
            seen=len(seen_slugs),
            new=len(new_slugs),
        )

        for slug in new_slugs:
            url = url_by_slug[slug]
            try:
                page = await self._get_text(url)
            except SourcePermanentError as e:
                log.warning("watchcollecting.skip_permanent", slug=slug, error=str(e))
                continue
            except SourceError as e:
                log.warning("watchcollecting.fetch_error", slug=slug, error=str(e))
                continue

            lot = _parse_lot(url, slug, page)
            if lot is None:
                # Non-live or sold — record the slug so we don't revisit it.
                self._mark_seen(slug, url)
                continue
            yield lot

    async def _bootstrap_seed(self, url_by_slug: dict[str, str]) -> None:
        """Insert ghost Lot rows for the current sitemap so first run doesn't flood."""
        now = datetime.now(UTC).replace(tzinfo=None)
        inserted = 0
        with session_scope() as session:
            existing = set(
                session.execute(select(Lot.source_lot_id).where(Lot.source == self.name))
                .scalars()
                .all()
            )
            for slug, url in url_by_slug.items():
                if slug in existing:
                    continue
                session.add(
                    Lot(
                        source=self.name,
                        source_lot_id=slug,
                        url=url,
                        title=slug,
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
        log.info("watchcollecting.bootstrap_seeded", inserted=inserted)

    def _mark_seen(self, slug: str, url: str) -> None:
        """Record a non-live slug so we don't re-fetch it on every poll."""
        now = datetime.now(UTC).replace(tzinfo=None)
        with session_scope() as session:
            existing = session.execute(
                select(Lot).where(Lot.source == self.name, Lot.source_lot_id == slug)
            ).scalar_one_or_none()
            if existing is not None:
                existing.last_checked_at = now
                return
            session.add(
                Lot(
                    source=self.name,
                    source_lot_id=slug,
                    url=url,
                    title=slug,
                    raw_json="{}",
                    first_seen_at=now,
                    last_checked_at=now,
                    notified=True,
                    ignored=True,
                )
            )


__all__: list[Any] = ["WatchCollectingScraper"]
