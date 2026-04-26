"""Telegram sending wrapper. ТЗ FR-08."""

from __future__ import annotations

import asyncio
import html
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import Application

from .config import get_runtime_config, get_settings
from .models import Lot
from .templates import (
    render_manual_reminder,
    render_new_lot,
    render_reminder_2h,
    render_reminder_24h,
)

log = structlog.get_logger(__name__)


@dataclass
class SendResult:
    ok: bool
    message_id: int | None
    error: str | None


def _keyboard_new_lot(lot: Lot) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🔗 Открыть лот", url=lot.url),
            InlineKeyboardButton("📷 Ещё фото", callback_data=f"photos:{lot.id}"),
        ],
        [
            InlineKeyboardButton("🔕 Игнорировать", callback_data=f"ignore:{lot.id}"),
            InlineKeyboardButton("⏰ Напомнить", callback_data=f"remind:{lot.id}"),
        ],
    ]
    return InlineKeyboardMarkup(rows)


def _keyboard_reminder_24h(lot: Lot) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔗 Открыть лот", url=lot.url),
                InlineKeyboardButton("📷 Ещё фото", callback_data=f"photos:{lot.id}"),
            ],
            [
                InlineKeyboardButton("🔕 Игнорировать", callback_data=f"ignore:{lot.id}"),
                InlineKeyboardButton("⏰ За 15 мин", callback_data=f"remind15:{lot.id}"),
            ],
        ]
    )


def _keyboard_reminder_2h(lot: Lot) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔗 Открыть лот", url=lot.url)]])


class Notifier:
    """Wraps python-telegram-bot's Application.bot and enforces throttle + retries."""

    def __init__(self, app: Application[Any, Any, Any, Any, Any, Any]) -> None:
        self._app = app
        self._owner_ids = list(get_settings().telegram_owner_ids)
        self._min_interval = 1.0 / max(get_runtime_config().notifications.throttle_per_second, 1)
        self._lock = asyncio.Lock()
        self._last_send = 0.0

    async def _throttle(self) -> None:
        now = asyncio.get_event_loop().time()
        wait = self._last_send + self._min_interval - now
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_send = asyncio.get_event_loop().time()

    async def _send_one(
        self,
        *,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None,
        photo: str | None,
    ) -> SendResult:
        async with self._lock:
            await self._throttle()
        for attempt in range(3):
            try:
                if photo:
                    msg = await self._app.bot.send_photo(
                        chat_id=chat_id,
                        photo=photo,
                        caption=text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=reply_markup,
                    )
                else:
                    msg = await self._app.bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=reply_markup,
                        disable_web_page_preview=True,
                    )
                return SendResult(True, msg.message_id, None)
            except RetryAfter as e:
                log.warning(
                    "telegram.retry_after", seconds=e.retry_after, attempt=attempt, chat_id=chat_id
                )
                await asyncio.sleep(float(e.retry_after) + 1)
            except Forbidden as e:
                log.error("telegram.forbidden", error=str(e), chat_id=chat_id)
                return SendResult(False, None, f"forbidden: {e}")
            except TelegramError as e:
                log.warning("telegram.error", error=str(e), attempt=attempt, chat_id=chat_id)
                if attempt == 2:
                    return SendResult(False, None, str(e))
                await asyncio.sleep(2**attempt)
        return SendResult(False, None, "exhausted retries")

    async def _send(
        self, *, text: str, reply_markup: InlineKeyboardMarkup, photo: str | None
    ) -> SendResult:
        """Broadcast to all owners. Return primary owner's result; log secondary failures."""
        if not self._owner_ids:
            return SendResult(False, None, "no owners configured")
        primary = await self._send_one(
            chat_id=self._owner_ids[0],
            text=text,
            reply_markup=reply_markup,
            photo=photo,
        )
        for chat_id in self._owner_ids[1:]:
            result = await self._send_one(
                chat_id=chat_id,
                text=text,
                reply_markup=reply_markup,
                photo=photo,
            )
            if not result.ok:
                log.warning("notifier.secondary_failed", chat_id=chat_id, error=result.error)
        return primary

    def _first_image(self, lot: Lot) -> str | None:
        if not lot.images_json:
            return None
        try:
            images = json.loads(lot.images_json)
        except json.JSONDecodeError:
            return None
        return images[0] if images else None

    async def send_new_lot(self, lot: Lot) -> SendResult:
        return await self._send(
            text=render_new_lot(lot),
            reply_markup=_keyboard_new_lot(lot),
            photo=self._first_image(lot),
        )

    async def send_reminder_24h(self, lot: Lot, previous_price: float | None) -> SendResult:
        return await self._send(
            text=render_reminder_24h(lot, previous_price),
            reply_markup=_keyboard_reminder_24h(lot),
            photo=None,
        )

    async def send_reminder_2h(self, lot: Lot) -> SendResult:
        return await self._send(
            text=render_reminder_2h(lot),
            reply_markup=_keyboard_reminder_2h(lot),
            photo=None,
        )

    async def send_manual_reminder(self, lot: Lot) -> SendResult:
        return await self._send(
            text=render_manual_reminder(lot),
            reply_markup=_keyboard_reminder_2h(lot),
            photo=None,
        )

    async def send_plain(self, text: str) -> SendResult:
        """For alerts / command responses — broadcast to all owners, no keyboard, no photo."""
        if not self._owner_ids:
            return SendResult(False, None, "no owners configured")
        primary = await self._send_one(
            chat_id=self._owner_ids[0],
            text=text,
            reply_markup=None,
            photo=None,
        )
        for chat_id in self._owner_ids[1:]:
            result = await self._send_one(
                chat_id=chat_id,
                text=text,
                reply_markup=None,
                photo=None,
            )
            if not result.ok:
                log.warning("notifier.secondary_failed", chat_id=chat_id, error=result.error)
        return primary

    async def send_safe(self, text: str) -> SendResult:
        """Alias for send_plain but HTML-escapes the input."""
        return await self.send_plain(html.escape(text))

    async def send_document(self, path: Path, caption: str | None = None) -> SendResult:
        """Upload a file to the primary owner. For T-407 (daily backup)."""
        if not self._owner_ids:
            return SendResult(False, None, "no owners configured")
        chat_id = self._owner_ids[0]
        async with self._lock:
            await self._throttle()
        try:
            with path.open("rb") as f:
                msg = await self._app.bot.send_document(
                    chat_id=chat_id,
                    document=f,
                    filename=path.name,
                    caption=caption,
                )
            return SendResult(True, msg.message_id, None)
        except TelegramError as e:
            log.warning("notifier.document_failed", chat_id=chat_id, error=str(e))
            return SendResult(False, None, str(e))
