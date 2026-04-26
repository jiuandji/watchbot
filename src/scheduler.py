"""APScheduler wiring: source polling + reminder dispatch. ТЗ FR-10, A-04."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .backup import create_backup, rotate_backups
from .config import get_runtime_config
from .db import session_scope
from .models import Lot, Notification, Reminder, Setting, SourceHealth
from .notifier import Notifier
from .pipeline import ingest_source
from .sources.base import SourceScraper
from .templates import render_error_rate_alert, render_source_silent_alert

# Don't alert when traffic is too low — 1-of-2 = 50% but is noise, not a signal.
_ERROR_RATE_MIN_SAMPLE = 10
_ERROR_RATE_LATCH_KEY = "error_rate_alert_at"
_ERROR_RATE_REPEAT_HOURS = 24

log = structlog.get_logger(__name__)


def _is_paused() -> bool:
    with session_scope() as session:
        row = session.get(Setting, "paused")
        return row is not None and row.value == "1"


async def _run_source(scraper_factory, notifier: Notifier) -> None:  # type: ignore[no-untyped-def]
    """Run a single source pass; respects the paused flag for notifications only."""
    scraper: SourceScraper = scraper_factory()
    try:
        await ingest_source(scraper, notifier)
    except Exception:
        log.exception("scheduler.source_job_failed", source=scraper.name)


async def _dispatch_reminders(notifier: Notifier) -> None:
    if _is_paused():
        return
    now = datetime.now(UTC).replace(tzinfo=None)
    due_ids: list[int] = []
    with session_scope() as session:
        rows = (
            session.execute(
                select(Reminder).where(Reminder.fired.is_(False), Reminder.fire_at <= now)
            )
            .scalars()
            .all()
        )
        for r in rows:
            due_ids.append(r.id)
            r.fired = True

    if not due_ids:
        return

    for reminder_id in due_ids:
        try:
            await _fire_reminder(reminder_id, notifier)
        except Exception:
            log.exception("scheduler.reminder_failed", reminder_id=reminder_id)


async def _fire_reminder(reminder_id: int, notifier: Notifier) -> None:
    with session_scope() as session:
        reminder = session.get(Reminder, reminder_id)
        if reminder is None:
            return
        lot = session.get(Lot, reminder.lot_id)
        if lot is None or lot.ignored:
            return
        kind = reminder.kind
        session.expunge(lot)
        previous_price = _previous_notified_price(session, lot.id)

    if kind == "24h":
        result = await notifier.send_reminder_24h(lot, previous_price)
    elif kind == "2h":
        result = await notifier.send_reminder_2h(lot)
    elif kind in ("manual_1h", "manual_15m"):
        result = await notifier.send_manual_reminder(lot)
    else:
        log.warning("scheduler.unknown_reminder_kind", kind=kind)
        return

    with session_scope() as session:
        session.add(
            Notification(
                lot_id=lot.id,
                kind=f"reminder_{kind}",
                telegram_message_id=result.message_id,
                sent_at=datetime.now(UTC).replace(tzinfo=None),
                status="ok" if result.ok else "failed",
                error=result.error,
            )
        )


def _previous_notified_price(session: Session, lot_id: int) -> float | None:
    first = session.execute(
        select(Notification)
        .where(Notification.lot_id == lot_id, Notification.kind == "new_lot")
        .order_by(Notification.sent_at.asc())
        .limit(1)
    ).scalar_one_or_none()
    if first is None:
        return None
    lot = session.get(Lot, lot_id)
    # Approximation: current_bid at the time of the original notification equals the
    # lot's first_seen snapshot — which is what got rendered. We store raw_json but
    # for v1 we compare against current_bid at reminder time vs the lot's stored value.
    return lot.current_bid if lot else None


async def _source_silence_watchdog(notifier: Notifier) -> None:
    cfg = get_runtime_config().alerts
    threshold_hours = cfg.source_silence_hours
    alerts_to_send: list[tuple[str, SourceHealth]] = []

    with session_scope() as session:
        rows = session.execute(select(SourceHealth)).scalars().all()
        now = datetime.now(UTC).replace(tzinfo=None)
        for row in rows:
            if row.last_success_at is None:
                continue
            idle = (now - row.last_success_at).total_seconds() / 3600
            if idle < threshold_hours:
                continue
            # Only alert once per silence window — use the Setting table as a latch.
            latch_key = f"silence_alert:{row.source}"
            latch = session.get(Setting, latch_key)
            stamp = row.last_failure_at or row.last_success_at
            latch_value = stamp.isoformat()
            if latch is not None and latch.value == latch_value:
                continue
            if latch is None:
                session.add(
                    Setting(
                        key=latch_key,
                        value=latch_value,
                        updated_at=datetime.now(UTC).replace(tzinfo=None),
                    )
                )
            else:
                latch.value = latch_value
                latch.updated_at = datetime.now(UTC).replace(tzinfo=None)
            alerts_to_send.append((row.source, row))

    for source, row in alerts_to_send:
        text = render_source_silent_alert(
            source=source,
            last_success=row.last_success_at,
            consecutive_failures=row.consecutive_failures,
            last_error=row.last_error,
        )
        await notifier.send_plain(text)


async def _run_daily_backup(notifier: Notifier) -> None:
    """T-406 + T-407 — backup the DB and ship it to the owner's Saved Messages.

    On failure, alert the owner via plain message instead of going silent.
    """
    cfg = get_runtime_config().backup
    if not cfg.enabled:
        return

    try:
        gz_path = create_backup()
    except Exception as e:
        log.exception("scheduler.backup_failed")
        await notifier.send_plain(f"⚠️ Ежедневный бэкап БД упал: <code>{e}</code>")
        return

    try:
        deleted = rotate_backups(keep_days=cfg.keep_days)
        if deleted:
            log.info("scheduler.backup_rotated", deleted=deleted)
    except Exception:
        log.exception("scheduler.backup_rotate_failed")

    size_mb = gz_path.stat().st_size / (1024 * 1024)
    caption = f"🗂 Бэкап БД · {gz_path.stem.removesuffix('.sqlite')} · {size_mb:.1f} МБ"
    result = await notifier.send_document(gz_path, caption=caption)
    if not result.ok:
        log.warning("scheduler.backup_send_failed", error=result.error)


async def _error_rate_watchdog(notifier: Notifier) -> None:
    """T-405 / FR-17 — alert when failed/total notifications over the last 24h
    exceeds the configured threshold. Latched via Setting to fire ≤ 1×/24h."""
    cfg = get_runtime_config().alerts
    threshold = cfg.daily_error_rate_threshold
    now = datetime.now(UTC).replace(tzinfo=None)
    since = now - timedelta(hours=24)

    with session_scope() as session:
        total = int(
            session.execute(
                select(func.count()).select_from(Notification).where(Notification.sent_at >= since)
            ).scalar_one()
        )
        if total < _ERROR_RATE_MIN_SAMPLE:
            return
        failed = int(
            session.execute(
                select(func.count())
                .select_from(Notification)
                .where(Notification.sent_at >= since)
                .where(Notification.status == "failed")
            ).scalar_one()
        )
        rate = failed / total
        if rate <= threshold:
            return

        latch = session.get(Setting, _ERROR_RATE_LATCH_KEY)
        if latch is not None:
            try:
                last = datetime.fromisoformat(latch.value)
            except ValueError:
                last = None
            if last is not None and (now - last).total_seconds() < _ERROR_RATE_REPEAT_HOURS * 3600:
                return

        if latch is None:
            session.add(Setting(key=_ERROR_RATE_LATCH_KEY, value=now.isoformat(), updated_at=now))
        else:
            latch.value = now.isoformat()
            latch.updated_at = now

    log.warning("scheduler.error_rate_alert", total=total, failed=failed, rate=rate)
    await notifier.send_plain(
        render_error_rate_alert(total=total, failed=failed, threshold=threshold)
    )


def build_scheduler(notifier: Notifier, scrapers: dict[str, object]) -> AsyncIOScheduler:
    """`scrapers` maps source name → callable returning a SourceScraper."""
    scheduler = AsyncIOScheduler(timezone="UTC")
    sources_cfg = get_runtime_config().sources

    for name, factory in scrapers.items():
        src_cfg = getattr(sources_cfg, name, None)
        if src_cfg is None or not src_cfg.enabled:
            log.info("scheduler.source_disabled", source=name)
            continue
        scheduler.add_job(
            _run_source,
            trigger="interval",
            minutes=src_cfg.poll_interval_minutes,
            args=[factory, notifier],
            id=f"poll_{name}",
            max_instances=1,
            coalesce=True,
        )

    scheduler.add_job(
        _dispatch_reminders,
        trigger="interval",
        minutes=1,
        args=[notifier],
        id="dispatch_reminders",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _source_silence_watchdog,
        trigger="interval",
        minutes=15,
        args=[notifier],
        id="silence_watchdog",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _error_rate_watchdog,
        trigger="interval",
        minutes=60,
        args=[notifier],
        id="error_rate_watchdog",
        max_instances=1,
        coalesce=True,
    )

    backup_cfg = get_runtime_config().backup
    if backup_cfg.enabled:
        scheduler.add_job(
            _run_daily_backup,
            trigger="cron",
            hour=backup_cfg.schedule_hour_msk,
            minute=0,
            timezone="Europe/Moscow",
            args=[notifier],
            id="daily_backup",
            max_instances=1,
            coalesce=True,
        )
    return scheduler


async def shutdown(scheduler: AsyncIOScheduler) -> None:
    scheduler.shutdown(wait=False)
    # Give running jobs a grace period.
    await asyncio.sleep(0.1)
