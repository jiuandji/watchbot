"""Ingest pipeline: scraper → normalize → filter → persist → notify.

Glues together the pieces so sources stay dumb (just yield RawLot)
and scheduling stays out of business logic.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_runtime_config
from .db import session_scope
from .filter_engine import evaluate
from .models import Lot, Notification, Reminder, SourceHealth
from .normalize import RawLot, extract_reference, extract_year, resolve_country
from .notifier import Notifier
from .sources.base import SourceScraper

log = structlog.get_logger(__name__)


def _raw_to_lot(raw: RawLot, brand: str, country: str) -> Lot:
    now = datetime.now(UTC).replace(tzinfo=None)
    reference = (
        raw.reference
        or extract_reference(brand, raw.title)
        or extract_reference(brand, raw.description)
    )
    year = raw.year or extract_year(raw.title) or extract_year(raw.description)
    auction_end: datetime | None = None
    if raw.auction_end_at:
        try:
            parsed = datetime.fromisoformat(raw.auction_end_at.replace("Z", "+00:00"))
            auction_end = parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed
        except ValueError:
            log.warning("pipeline.bad_end_date", value=raw.auction_end_at, source=raw.source)

    return Lot(
        source=raw.source,
        source_lot_id=raw.source_lot_id,
        url=raw.url,
        brand=brand,
        model=raw.model,
        reference=reference,
        year=year,
        title=raw.title,
        description=raw.description,
        seller_country=country,
        seller_city=raw.seller_city,
        estimate_low=raw.estimate_low,
        estimate_high=raw.estimate_high,
        current_bid=raw.current_bid,
        currency=raw.currency,
        images_json=json.dumps(raw.images) if raw.images else None,
        auction_end_at=auction_end,
        raw_json=raw.raw_json,
        first_seen_at=now,
        last_checked_at=now,
        notified=False,
        ignored=False,
    )


def _schedule_reminders(session: Session, lot: Lot) -> None:
    if lot.auction_end_at is None:
        return
    cfg = get_runtime_config().reminders
    if not cfg.enabled:
        return
    now = datetime.now(UTC).replace(tzinfo=None)
    for hours in cfg.offsets_hours:
        fire_at = lot.auction_end_at - timedelta(hours=hours)
        if fire_at <= now:
            continue
        session.add(Reminder(lot_id=lot.id, kind=f"{hours}h", fire_at=fire_at, fired=False))


def _find_cross_source_duplicate(session: Session, lot: Lot) -> int | None:
    """T-203: match the same physical watch across different sources.

    Conservative — requires brand + reference + year all set, and the candidate
    must come from a different source, be neither ghost (ignored) nor itself a
    duplicate. Returns the id of the canonical (older) lot or None.
    """
    if not (lot.brand and lot.reference and lot.year):
        return None
    stmt = (
        select(Lot.id)
        .where(Lot.brand == lot.brand)
        .where(Lot.reference == lot.reference)
        .where(Lot.year == lot.year)
        .where(Lot.source != lot.source)
        .where(Lot.ignored.is_(False))
        .where(Lot.duplicate_of_lot_id.is_(None))
        .where(Lot.id != lot.id)
        .order_by(Lot.first_seen_at.asc())
        .limit(1)
    )
    return session.execute(stmt).scalar_one_or_none()


@dataclass(frozen=True)
class UpsertResult:
    """Outcome of `_upsert`. `lot_id` is the new id iff the lot is fresh AND
    is not a cross-source duplicate (i.e. should be notified)."""

    lot_id: int | None
    duplicate_of: int | None = None  # set iff a cross-source dup was detected (T-203)


def _upsert(raw: RawLot, brand: str, country: str) -> UpsertResult:
    """Persist a newly-accepted lot. Returns:
    - `UpsertResult(lot_id=N)` for fresh lots that should be notified;
    - `UpsertResult(lot_id=None, duplicate_of=K)` for cross-source duplicates;
    - `UpsertResult(lot_id=None)` for already-known `(source, source_lot_id)`.
    """
    with session_scope() as session:
        existing = session.execute(
            select(Lot).where(Lot.source == raw.source, Lot.source_lot_id == raw.source_lot_id)
        ).scalar_one_or_none()
        if existing is not None:
            existing.last_checked_at = datetime.now(UTC).replace(tzinfo=None)
            if raw.current_bid is not None:
                existing.current_bid = raw.current_bid
            return UpsertResult(lot_id=None)

        lot = _raw_to_lot(raw, brand, country)
        session.add(lot)
        session.flush()

        canonical_id = _find_cross_source_duplicate(session, lot)
        if canonical_id is not None:
            lot.duplicate_of_lot_id = canonical_id
            lot.notified = True  # suppress notification — canonical lot already pinged the owner
            log.info(
                "pipeline.cross_source_duplicate",
                source=lot.source,
                lot_id=lot.id,
                canonical_lot_id=canonical_id,
                brand=lot.brand,
                reference=lot.reference,
                year=lot.year,
            )
            return UpsertResult(lot_id=None, duplicate_of=canonical_id)

        _schedule_reminders(session, lot)
        return UpsertResult(lot_id=lot.id)


def _mark_rejected(raw: RawLot) -> None:
    """Ghost-row a rejected lot so scrapers don't re-fetch it next poll.

    Without this, lots rejected by filter_engine (wrong brand, blacklisted
    country, etc.) never land in the DB and reappear as "new" on every
    hourly pass, wasting detail-page requests. Ghost rows are marked
    ignored+notified so no downstream job touches them.
    """
    now = datetime.now(UTC).replace(tzinfo=None)
    with session_scope() as session:
        existing = session.execute(
            select(Lot).where(Lot.source == raw.source, Lot.source_lot_id == raw.source_lot_id)
        ).scalar_one_or_none()
        if existing is not None:
            existing.last_checked_at = now
            return
        session.add(
            Lot(
                source=raw.source,
                source_lot_id=raw.source_lot_id,
                url=raw.url,
                title=raw.title[:200] if raw.title else raw.source_lot_id,
                raw_json="{}",
                first_seen_at=now,
                last_checked_at=now,
                notified=True,
                ignored=True,
            )
        )


async def _notify_new(lot_id: int, notifier: Notifier) -> bool:
    """Load the lot, send a notification, record the result. Returns True on success."""
    with session_scope() as session:
        lot = session.get(Lot, lot_id)
        if lot is None:
            return False
        # Detach so async send doesn't touch the session after close.
        session.expunge(lot)

    result = await notifier.send_new_lot(lot)

    with session_scope() as session:
        session.add(
            Notification(
                lot_id=lot_id,
                kind="new_lot",
                telegram_message_id=result.message_id,
                sent_at=datetime.now(UTC).replace(tzinfo=None),
                status="ok" if result.ok else "failed",
                error=result.error,
            )
        )
        if result.ok:
            managed = session.get(Lot, lot_id)
            if managed is not None:
                managed.notified = True
    return result.ok


async def ingest_source(scraper: SourceScraper, notifier: Notifier) -> dict[str, int]:
    """Run one discovery pass for a single source. Returns counters for metrics."""
    counters = {"seen": 0, "new": 0, "accepted": 0, "notified": 0, "rejected": 0, "duplicates": 0}
    error: str | None = None
    new_lot_ids: list[int] = []

    try:
        async with scraper:
            async for raw in scraper.discover():
                counters["seen"] += 1
                decision = evaluate(raw)
                if not decision.accepted:
                    counters["rejected"] += 1
                    log.debug(
                        "pipeline.rejected",
                        source=raw.source,
                        id=raw.source_lot_id,
                        reason=decision.reason,
                    )
                    _mark_rejected(raw)
                    continue
                assert decision.brand and decision.country
                counters["accepted"] += 1
                result = _upsert(raw, decision.brand, decision.country)
                if result.lot_id is not None:
                    counters["new"] += 1
                    new_lot_ids.append(result.lot_id)
                elif result.duplicate_of is not None:
                    counters["duplicates"] += 1
    except Exception as e:
        log.exception("pipeline.source_failed", source=scraper.name)
        error = f"{type(e).__name__}: {e}"

    for lot_id in new_lot_ids:
        try:
            if await _notify_new(lot_id, notifier):
                counters["notified"] += 1
        except Exception:
            log.exception("pipeline.notify_failed", lot_id=lot_id)

    _record_health(scraper.name, error)
    log.info("pipeline.source_done", source=scraper.name, **counters, error=error)
    return counters


def _record_health(source: str, error: str | None) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    with session_scope() as session:
        row = session.get(SourceHealth, source)
        if row is None:
            row = SourceHealth(source=source, consecutive_failures=0)
            session.add(row)
        if error is None:
            row.last_success_at = now
            row.consecutive_failures = 0
            row.last_error = None
        else:
            row.last_failure_at = now
            row.consecutive_failures += 1
            row.last_error = error[:1000]


def resolve_raw_country(raw: RawLot) -> str | None:
    """Helper exposed for tests/diagnostics."""
    return resolve_country(country=raw.seller_country_raw, city=raw.seller_city)
