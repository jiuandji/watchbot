"""Notifier tests (T-119): мокаем `app.bot`, проверяем что send_* вызывает Telegram
с правильным текстом, parse_mode=HTML и клавиатурой."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.models import Lot
from src.notifier import Notifier


def _lot(**overrides: Any) -> Lot:
    now = datetime(2026, 4, 26, 12, 0, 0)
    base: dict[str, Any] = {
        "id": 42,
        "source": "catawiki",
        "source_lot_id": "abc-1",
        "url": "https://www.catawiki.com/en/l/abc-1",
        "brand": "Rolex",
        "model": "Submariner",
        "reference": "16610",
        "year": 2003,
        "title": "Rolex Submariner 16610",
        "description": "Original dial, unpolished case.",
        "seller_country": "DE",
        "seller_city": None,
        "estimate_low": 8500.0,
        "estimate_high": 12000.0,
        "current_bid": None,
        "currency": "EUR",
        "images_json": json.dumps(
            [
                "https://img.example/1.jpg",
                "https://img.example/2.jpg",
                "https://img.example/3.jpg",
            ]
        ),
        "auction_end_at": now + timedelta(days=2),
        "raw_json": "{}",
        "first_seen_at": now,
        "last_checked_at": now,
        "notified": False,
        "ignored": False,
    }
    base.update(overrides)
    return Lot(**base)


def _build_notifier(owner_ids: list[int] | None = None) -> tuple[Notifier, MagicMock]:
    """Build a Notifier with a mocked telegram Application; returns (notifier, mock_bot)."""
    app = MagicMock()
    bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 555
    bot.send_message = AsyncMock(return_value=sent_msg)
    bot.send_photo = AsyncMock(return_value=sent_msg)
    app.bot = bot
    notifier = Notifier(app)
    if owner_ids is not None:
        notifier._owner_ids = owner_ids  # bypass config for explicit fixtures
    # Disable throttle in tests so the lock doesn't add measurable delay.
    notifier._min_interval = 0.0
    return notifier, bot


@pytest.mark.asyncio
async def test_send_new_lot_uses_send_photo_with_first_image() -> None:
    notifier, bot = _build_notifier(owner_ids=[111])
    lot = _lot()

    result = await notifier.send_new_lot(lot)

    assert result.ok
    assert result.message_id == 555
    bot.send_photo.assert_awaited_once()
    bot.send_message.assert_not_awaited()
    kwargs = bot.send_photo.await_args.kwargs
    assert kwargs["chat_id"] == 111
    assert kwargs["photo"] == "https://img.example/1.jpg"
    assert kwargs["parse_mode"].name == "HTML"
    # Caption carries the rendered template.
    assert "Rolex" in kwargs["caption"]
    assert "Submariner" in kwargs["caption"]
    # Inline keyboard has 2 rows × 2 buttons (Open / Photos / Ignore / Remind).
    rows = kwargs["reply_markup"].inline_keyboard
    assert len(rows) == 2
    assert len(rows[0]) == 2 and len(rows[1]) == 2


@pytest.mark.asyncio
async def test_send_new_lot_falls_back_to_send_message_without_image() -> None:
    notifier, bot = _build_notifier(owner_ids=[111])
    lot = _lot(images_json=None)

    result = await notifier.send_new_lot(lot)

    assert result.ok
    bot.send_message.assert_awaited_once()
    bot.send_photo.assert_not_awaited()
    kwargs = bot.send_message.await_args.kwargs
    assert kwargs["disable_web_page_preview"] is True


@pytest.mark.asyncio
async def test_send_new_lot_handles_invalid_images_json() -> None:
    notifier, bot = _build_notifier(owner_ids=[111])
    lot = _lot(images_json="{not valid json")

    result = await notifier.send_new_lot(lot)

    assert result.ok
    bot.send_message.assert_awaited_once()
    bot.send_photo.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_reminder_24h_uses_text_only_with_compact_keyboard() -> None:
    notifier, bot = _build_notifier(owner_ids=[111])
    lot = _lot(current_bid=9200.0)

    await notifier.send_reminder_24h(lot, previous_price=8000.0)

    bot.send_message.assert_awaited_once()
    bot.send_photo.assert_not_awaited()
    kwargs = bot.send_message.await_args.kwargs
    assert "24 часа" in kwargs["text"]
    assert "было" in kwargs["text"]  # delta rendered
    rows = kwargs["reply_markup"].inline_keyboard
    assert len(rows) == 2  # open/photos + ignore/remind15


@pytest.mark.asyncio
async def test_send_reminder_2h_has_single_open_button() -> None:
    notifier, bot = _build_notifier(owner_ids=[111])
    lot = _lot()

    await notifier.send_reminder_2h(lot)

    bot.send_message.assert_awaited_once()
    kwargs = bot.send_message.await_args.kwargs
    assert "2 часа" in kwargs["text"]
    rows = kwargs["reply_markup"].inline_keyboard
    assert len(rows) == 1
    assert len(rows[0]) == 1  # only «Открыть лот»


@pytest.mark.asyncio
async def test_broadcasts_to_all_owners() -> None:
    notifier, bot = _build_notifier(owner_ids=[111, 222, 333])
    lot = _lot(images_json=None)

    await notifier.send_new_lot(lot)

    assert bot.send_message.await_count == 3
    chat_ids = [call.kwargs["chat_id"] for call in bot.send_message.await_args_list]
    assert chat_ids == [111, 222, 333]


@pytest.mark.asyncio
async def test_no_owners_returns_failed_result() -> None:
    notifier, bot = _build_notifier(owner_ids=[])
    lot = _lot()

    result = await notifier.send_new_lot(lot)

    assert not result.ok
    assert result.error is not None
    assert "owners" in result.error
    bot.send_message.assert_not_awaited()
    bot.send_photo.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_plain_skips_keyboard_and_photo() -> None:
    notifier, bot = _build_notifier(owner_ids=[111])

    await notifier.send_plain("⚠️ источник молчит")

    bot.send_message.assert_awaited_once()
    kwargs = bot.send_message.await_args.kwargs
    assert kwargs["text"] == "⚠️ источник молчит"
    assert kwargs["reply_markup"] is None


@pytest.mark.asyncio
async def test_telegram_error_returns_failed_result() -> None:
    from telegram.error import TelegramError

    notifier, bot = _build_notifier(owner_ids=[111])
    bot.send_message = AsyncMock(side_effect=TelegramError("boom"))

    result = await notifier.send_plain("hello")

    assert not result.ok
    assert result.error == "boom"
    assert bot.send_message.await_count == 3  # 3 retries before giving up
