"""Scheduler watchdog tests (T-405 + sanity for silence watchdog)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.db import session_scope
from src.models import Notification, Setting
from src.scheduler import _ERROR_RATE_LATCH_KEY, _error_rate_watchdog


def _add_notifications(*, ok: int, failed: int, age_hours: float = 1.0) -> None:
    """Insert `ok` ok-notifications and `failed` failed ones, all `age_hours` ago."""
    sent_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=age_hours)
    with session_scope() as s:
        # Notification.lot_id is FK NOT NULL — but pytest's tmp_db creates an empty
        # schema, and SQLite doesn't enforce FK by default. We bypass with a synthetic
        # lot row.
        from src.models import Lot

        lot = Lot(
            source="test",
            source_lot_id="x",
            url="https://example.com",
            title="t",
            raw_json="{}",
            first_seen_at=sent_at,
            last_checked_at=sent_at,
        )
        s.add(lot)
        s.flush()
        for _ in range(ok):
            s.add(
                Notification(
                    lot_id=lot.id, kind="new_lot", sent_at=sent_at, status="ok", error=None
                )
            )
        for _ in range(failed):
            s.add(
                Notification(
                    lot_id=lot.id,
                    kind="new_lot",
                    sent_at=sent_at,
                    status="failed",
                    error="boom",
                )
            )


def _mock_notifier() -> Any:
    notifier = MagicMock()
    notifier.send_plain = AsyncMock()
    return notifier


@pytest.mark.asyncio
async def test_no_alert_below_min_sample(tmp_db: None) -> None:
    """3 totals < min sample (10), нельзя алертить даже при 100% ошибок."""
    _add_notifications(ok=0, failed=3)
    notifier = _mock_notifier()
    await _error_rate_watchdog(notifier)
    notifier.send_plain.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_alert_below_threshold(tmp_db: None) -> None:
    _add_notifications(ok=18, failed=2)  # 10% < 50% порога
    notifier = _mock_notifier()
    await _error_rate_watchdog(notifier)
    notifier.send_plain.assert_not_awaited()


@pytest.mark.asyncio
async def test_alert_when_above_threshold(tmp_db: None) -> None:
    _add_notifications(ok=4, failed=8)  # 8/12 ≈ 67%
    notifier = _mock_notifier()
    await _error_rate_watchdog(notifier)
    notifier.send_plain.assert_awaited_once()
    text = notifier.send_plain.await_args.args[0]
    assert "Высокий процент ошибок" in text
    assert "8 из 12" in text


@pytest.mark.asyncio
async def test_latch_suppresses_repeat(tmp_db: None) -> None:
    """После первого алерта повторный в течение 24ч не отправляется."""
    _add_notifications(ok=4, failed=8)
    notifier = _mock_notifier()
    await _error_rate_watchdog(notifier)
    assert notifier.send_plain.await_count == 1

    notifier2 = _mock_notifier()
    await _error_rate_watchdog(notifier2)
    notifier2.send_plain.assert_not_awaited()


@pytest.mark.asyncio
async def test_latch_releases_after_24h(tmp_db: None) -> None:
    _add_notifications(ok=4, failed=8)
    # Pre-seed an old latch (25h ago) — should NOT suppress.
    old = (datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=25)).isoformat()
    with session_scope() as s:
        s.add(
            Setting(
                key=_ERROR_RATE_LATCH_KEY,
                value=old,
                updated_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
    notifier = _mock_notifier()
    await _error_rate_watchdog(notifier)
    notifier.send_plain.assert_awaited_once()


@pytest.mark.asyncio
async def test_old_notifications_outside_window_are_ignored(tmp_db: None) -> None:
    """48h-old failures don't count against the 24h window."""
    _add_notifications(ok=4, failed=8, age_hours=48)
    notifier = _mock_notifier()
    await _error_rate_watchdog(notifier)
    notifier.send_plain.assert_not_awaited()
