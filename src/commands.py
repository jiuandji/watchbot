"""Command handlers for the owner-only Telegram bot. ТЗ FR-09."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from html import escape as html_escape
from typing import Any
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import func, or_, select
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
    Update,
)
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .config import get_filters_config, get_runtime_config, get_settings
from .db import session_scope
from .models import Lot, Notification, Reminder, Setting, SourceHealth
from .templates import COUNTRY_DISPLAY, SOURCE_DISPLAY, render_new_lot

_BLACKLIST_COUNTRY_DISPLAY: dict[str, tuple[str, str]] = {
    "TW": ("🇹🇼", "Тайвань"),
    "JP": ("🇯🇵", "Япония"),
    "AE": ("🇦🇪", "ОАЭ"),
    "TR": ("🇹🇷", "Турция"),
    "GB": ("🇬🇧", "Великобритания"),
    "US": ("🇺🇸", "США"),
}

log = structlog.get_logger(__name__)

_RU_MONTH_ABBR = [
    "",
    "янв",
    "фев",
    "мар",
    "апр",
    "мая",
    "июн",
    "июл",
    "авг",
    "сен",
    "окт",
    "ноя",
    "дек",
]


def _is_owner(update: Update) -> bool:
    user = update.effective_user
    return user is not None and user.id in get_settings().telegram_owner_ids


def _owner_message(update: Update) -> Message | None:
    """Return update.message iff it came from the owner. Silently drops otherwise."""
    if not _is_owner(update):
        log.warning(
            "command.unauthorized",
            user_id=getattr(update.effective_user, "id", None),
            text=getattr(update.message, "text", None),
        )
        return None
    return update.message


def _is_paused() -> bool:
    with session_scope() as session:
        row = session.get(Setting, "paused")
        return row is not None and row.value == "1"


def _set_paused(value: bool) -> None:
    with session_scope() as session:
        row = session.get(Setting, "paused")
        if row is None:
            row = Setting(
                key="paused",
                value="1" if value else "0",
                updated_at=datetime.now(UTC).replace(tzinfo=None),
            )
            session.add(row)
        else:
            row.value = "1" if value else "0"
            row.updated_at = datetime.now(UTC).replace(tzinfo=None)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return
    await message.reply_html(
        "🕰 <b>Часовой дозор</b> запущен.\n\n"
        "Бот будет присылать новые лоты по настроенным брендам и странам. "
        "Справка: /help"
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return
    text = (
        "🕰 <b>Часовой дозор · справка</b>\n\n"
        "<b>Мониторинг</b>\n"
        "/status — состояние бота и источников\n"
        "/stats — статистика за 24ч и 7 дней\n"
        "/last [n] — последние n уведомлений (до 20)\n"
        "/sources — подробный статус источников\n"
        "/filters — мой whitelist брендов и blacklist стран\n"
        "/available — живые лоты, подходящие под фильтры\n\n"
        "<b>Управление</b>\n"
        "/pause — приостановить уведомления\n"
        "/resume — возобновить\n"
        "/unignore &lt;lot_id&gt; — снять метку «игнорировать»\n\n"
        "<b>Автоматически</b>\n"
        "• опрос — каждые 30–180 минут (по источнику)\n"
        "• напоминания — за 24ч и 2ч до закрытия\n"
        "• алерты — если источник не отвечает 6+ часов\n\n"
        "Бренды и страны меняются в config/filters.yaml\n"
        "(перечитывается без рестарта)."
    )
    await message.reply_html(text)


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return
    tz = ZoneInfo(get_runtime_config().notifications.display_timezone)
    now = datetime.now(tz)

    with session_scope() as session:
        rows = session.execute(select(SourceHealth)).scalars().all()
        healths = {r.source: r for r in rows}
        sent_24h = session.execute(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.sent_at >= datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=24)
            )
            .where(Notification.status == "ok")
        ).scalar_one()

    all_stale = True
    per_source_lines: list[str] = []
    for name in ("catawiki", "escrapalia", "watchcollecting", "ebay"):
        h = healths.get(name)
        display = SOURCE_DISPLAY[name].ljust(14)
        if h is None or h.last_success_at is None:
            per_source_lines.append(f"• {display} ❓ ещё не опрашивался")
            continue
        last = h.last_success_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
        delta = now - last
        if delta < timedelta(hours=6):
            all_stale = False
        icon = "✅" if h.consecutive_failures == 0 else "⚠️"
        ago = _format_ago(delta)
        tail = f" ({h.consecutive_failures} ошиб.)" if h.consecutive_failures else ""
        per_source_lines.append(f"• {display} {icon} {ago}{tail}")

    if _is_paused():
        header = "⏸ <b>На паузе</b>"
    elif all_stale and healths:
        header = "🔴 <b>Ошибка</b>"
    else:
        header = "🟢 <b>Активен</b>"

    body = "\n".join(
        [
            header,
            "",
            "📊 Источники:",
            *per_source_lines,
            "",
            f"📬 Уведомлений за 24ч: {sent_24h}",
        ]
    )
    await message.reply_html(body)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return

    now = datetime.now(UTC).replace(tzinfo=None)
    since_24h = now - timedelta(hours=24)
    since_7d = now - timedelta(days=7)

    with session_scope() as session:

        def _count_notifs(since: datetime, status: str | None = None) -> int:
            stmt = (
                select(func.count()).select_from(Notification).where(Notification.sent_at >= since)
            )
            if status is not None:
                stmt = stmt.where(Notification.status == status)
            return int(session.execute(stmt).scalar_one())

        def _count_lots(since: datetime) -> int:
            return int(
                session.execute(
                    select(func.count()).select_from(Lot).where(Lot.first_seen_at >= since)
                ).scalar_one()
            )

        def _count_reminders_fired(since: datetime) -> int:
            return int(
                session.execute(
                    select(func.count())
                    .select_from(Reminder)
                    .where(Reminder.fire_at >= since)
                    .where(Reminder.fired.is_(True))
                ).scalar_one()
            )

        notifs_24h_ok = _count_notifs(since_24h, "ok")
        notifs_24h_err = _count_notifs(since_24h, "failed")
        notifs_7d_ok = _count_notifs(since_7d, "ok")
        notifs_7d_err = _count_notifs(since_7d, "failed")
        lots_24h = _count_lots(since_24h)
        lots_7d = _count_lots(since_7d)
        reminders_24h = _count_reminders_fired(since_24h)
        reminders_7d = _count_reminders_fired(since_7d)

        total_lots = int(session.execute(select(func.count()).select_from(Lot)).scalar_one())
        ignored_lots = int(
            session.execute(
                select(func.count()).select_from(Lot).where(Lot.ignored.is_(True))
            ).scalar_one()
        )

        per_source_24h = session.execute(
            select(Lot.source, func.count())
            .where(Lot.first_seen_at >= since_24h)
            .group_by(Lot.source)
        ).all()

    per_source_lines: list[str] = []
    for src, cnt in per_source_24h:
        display = SOURCE_DISPLAY.get(src, src)
        per_source_lines.append(f"  • {display}: {cnt}")
    if not per_source_lines:
        per_source_lines.append("  • (за 24ч новых лотов нет)")

    lines = [
        "📊 <b>Статистика</b>",
        "",
        "<b>За 24 часа</b>",
        f"• Уведомлений: {notifs_24h_ok}"
        + (f" (ошибок: {notifs_24h_err})" if notifs_24h_err else ""),
        f"• Новых лотов: {lots_24h}",
        f"• Напоминаний: {reminders_24h}",
        "",
        "<b>Лоты по источникам за 24ч</b>",
        *per_source_lines,
        "",
        "<b>За 7 дней</b>",
        f"• Уведомлений: {notifs_7d_ok}" + (f" (ошибок: {notifs_7d_err})" if notifs_7d_err else ""),
        f"• Новых лотов: {lots_7d}",
        f"• Напоминаний: {reminders_7d}",
        "",
        "<b>Всего в БД</b>",
        f"• Лотов: {total_lots}",
        f"• Игнорируется: {ignored_lots}",
    ]
    await message.reply_html("\n".join(lines))


async def cmd_filters(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return

    cfg = get_filters_config()

    brand_lines = [f"  • {b}" for b in cfg.whitelist_brands]
    country_lines = []
    for code in cfg.blacklist_countries:
        flag, name = _BLACKLIST_COUNTRY_DISPLAY.get(code, ("🏳", code))
        country_lines.append(f"  • {flag} {name} ({code})")

    ebay_kw_preview = ", ".join(cfg.ebay_anti_fake_keywords[:6])
    if len(cfg.ebay_anti_fake_keywords) > 6:
        ebay_kw_preview += f" … +{len(cfg.ebay_anti_fake_keywords) - 6}"

    lines = [
        "🎯 <b>Мои фильтры</b>",
        "",
        f"<b>Whitelist брендов</b> — {len(cfg.whitelist_brands)}:",
        *brand_lines,
        "",
        f"<b>Blacklist стран продавца</b> — {len(cfg.blacklist_countries)}:",
        *country_lines,
        "",
        "<b>eBay-специфика</b>",
        f"  • min feedback_score: {cfg.ebay_seller.min_feedback_score}",
        f"  • min feedback_percent: {cfg.ebay_seller.min_feedback_percent}%",
        f"  • анти-fake ключевики ({len(cfg.ebay_anti_fake_keywords)}): <code>{ebay_kw_preview}</code>",
        "",
        "<i>Правила меняются в config/filters.yaml,\nперечитываются без рестарта (SIGHUP).</i>",
    ]
    await message.reply_html("\n".join(lines))


async def cmd_available(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show live lots that currently satisfy my whitelist + blacklist filters."""
    message = _owner_message(update)
    if message is None:
        return

    cfg = get_filters_config()
    now_utc = datetime.now(UTC).replace(tzinfo=None)

    with session_scope() as session:
        stmt = (
            select(Lot)
            .where(Lot.ignored.is_(False))
            .where(Lot.brand.in_(cfg.whitelist_brands))
            .where(
                or_(
                    Lot.seller_country.is_(None),
                    Lot.seller_country.notin_(cfg.blacklist_countries),
                )
            )
            .where(or_(Lot.auction_end_at.is_(None), Lot.auction_end_at > now_utc))
            .order_by(Lot.auction_end_at.is_(None), Lot.auction_end_at.asc())
        )
        lots = session.execute(stmt).scalars().all()
        for lot in lots:
            session.expunge(lot)

    if not lots:
        await message.reply_html(
            "🎯 <b>Доступные лоты</b>\n\n"
            "Пока ничего не подходит под мои фильтры.\n"
            "Whitelist брендов и blacklist стран — см. /filters."
        )
        return

    cap = 20
    shown = lots[:cap]
    lines = [
        f"🎯 <b>Доступные лоты</b> — {len(lots)}"
        + (f" (показаны первые {cap})" if len(lots) > cap else ""),
        "",
    ]
    for i, lot in enumerate(shown, 1):
        brand_model = f"{lot.brand or ''} {lot.model or lot.reference or ''}".strip()
        flag = "🏳"
        if lot.seller_country:
            flag = COUNTRY_DISPLAY.get(lot.seller_country, ("🏳", ""))[0]
        src = SOURCE_DISPLAY.get(lot.source, lot.source)

        if lot.auction_end_at is not None:
            delta = lot.auction_end_at - now_utc
            when = _format_until(delta) if delta.total_seconds() > 0 else "скоро"
        else:
            when = "без срока"

        price = ""
        if lot.current_bid is not None:
            cur = lot.currency or ""
            price = f" · {int(lot.current_bid)} {cur}".rstrip()

        href = html_escape(lot.url, quote=True)
        name_html = html_escape(brand_model) or "лот"
        lines.append(f'<b>{i}.</b> 🕰 <a href="{href}">{name_html}</a>')
        lines.append(f"{flag} · {src} · до закрытия: {when}{price}")
        lines.append(f"→ /lot_{lot.id}")
        lines.append("")

    await message.reply_html("\n".join(lines).rstrip(), disable_web_page_preview=True)


async def cmd_sources(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return

    runtime = get_runtime_config()
    tz = ZoneInfo(runtime.notifications.display_timezone)
    now = datetime.now(tz)

    with session_scope() as session:
        rows = session.execute(select(SourceHealth)).scalars().all()
        healths = {r.source: r for r in rows}

    sources_cfg = {
        "catawiki": runtime.sources.catawiki,
        "escrapalia": runtime.sources.escrapalia,
        "watchcollecting": runtime.sources.watchcollecting,
        "ebay": runtime.sources.ebay,
    }

    blocks: list[str] = ["📡 <b>Источники</b>", ""]
    for name, cfg in sources_cfg.items():
        display = SOURCE_DISPLAY.get(name, name)
        h = healths.get(name)

        if not cfg.enabled:
            status_line = "⏸ отключён в конфиге"
        elif h is None or h.last_success_at is None:
            status_line = "❓ ещё не опрашивался"
        elif h.consecutive_failures == 0:
            status_line = "✅ активен"
        else:
            status_line = f"⚠️ {h.consecutive_failures} ошиб. подряд"

        block = [f"<b>{display}</b>", f"  {status_line}"]

        if h is not None and h.last_success_at is not None:
            last = h.last_success_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
            ago = _format_ago(now - last)
            block.append(f"  Последний успех: {ago}")

        if h is not None and h.last_failure_at is not None and h.consecutive_failures > 0:
            last_fail = h.last_failure_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
            block.append(f"  Последняя ошибка: {_format_ago(now - last_fail)}")
            if h.last_error:
                err = h.last_error[:80]
                block.append(f"  Текст: <code>{err}</code>")

        block.append(f"  Опрос: каждые {cfg.poll_interval_minutes} мин")
        blocks.append("\n".join(block))
        blocks.append("")

    await message.reply_html("\n".join(blocks).rstrip())


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return
    _set_paused(True)
    await message.reply_html(
        "⏸ <b>Пауза включена</b>\n\n"
        "Опрос источников продолжается, но уведомления не отправляются.\n"
        "Возобновить: /resume"
    )


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return
    _set_paused(False)
    await message.reply_html(
        "▶️ <b>Уведомления возобновлены</b>\n\n"
        "Пропущенные лоты не досылаются. Посмотреть пропущенное: /last 20"
    )


async def cmd_last(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return
    n = 5
    if context.args:
        try:
            n = max(1, min(20, int(context.args[0])))
        except ValueError:
            await message.reply_html("⚠️ Нужно целое число: <code>/last 5</code>")
            return

    tz = ZoneInfo(get_runtime_config().notifications.display_timezone)
    with session_scope() as session:
        rows = (
            session.execute(
                select(Lot)
                .where(Lot.notified.is_(True))
                .order_by(Lot.first_seen_at.desc())
                .limit(n)
            )
            .scalars()
            .all()
        )

    if not rows:
        await message.reply_html(
            "📋 Пока уведомлений нет.\n\n"
            "Это нормально, если бот только запущен или по whitelist-брендам "
            "за последнее время не было новых лотов из разрешённых стран."
        )
        return

    lines = [f"📋 <b>Последние {len(rows)} уведомлений</b>", ""]
    for i, lot in enumerate(rows, 1):
        local = lot.first_seen_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
        when = f"{local.day} {_RU_MONTH_ABBR[local.month]} {local:%H:%M}"
        brand_model = f"{lot.brand or ''} {lot.model or lot.reference or ''}".strip()
        flag = "🏳"
        if lot.seller_country:
            flag = COUNTRY_DISPLAY.get(lot.seller_country, ("🏳", ""))[0]
        href = html_escape(lot.url, quote=True)
        name_html = html_escape(brand_model) or "лот"
        lines.append(f'<b>{i}.</b> 🕰 <a href="{href}">{name_html}</a>')
        lines.append(f"{flag} · {lot.source} · {when}")
        lines.append(f"→ /lot_{lot.id}")
        lines.append("")
    await message.reply_html("\n".join(lines), disable_web_page_preview=True)


async def cmd_lot_dynamic(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for /lot_<id> — command name resolved from message text."""
    message = _owner_message(update)
    if message is None:
        return
    text = message.text or ""
    if not text.startswith("/lot_"):
        return
    try:
        lot_id = int(text.split("_", 1)[1].split("@")[0].split()[0])
    except (ValueError, IndexError):
        await message.reply_html("⚠️ Неверный формат: <code>/lot_12345</code>")
        return

    with session_scope() as session:
        lot = session.get(Lot, lot_id)
        if lot is None:
            await message.reply_html(f"Лот с ID {lot_id} не найден.")
            return
        session.expunge(lot)

    await message.reply_html(render_new_lot(lot), disable_web_page_preview=True)


async def cmd_unignore(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = _owner_message(update)
    if message is None:
        return
    if not context.args:
        await message.reply_html("⚠️ Нужно указать ID лота: <code>/unignore 12847</code>")
        return
    try:
        lot_id = int(context.args[0])
    except ValueError:
        await message.reply_html("⚠️ ID должен быть числом.")
        return
    with session_scope() as session:
        lot = session.get(Lot, lot_id)
        if lot is None:
            await message.reply_html(f"Лот с ID {lot_id} не найден.")
            return
        lot.ignored = False
    await message.reply_html(f"✅ Лот {lot_id} снова в мониторинге.")


def _kb_default(lot: Lot) -> InlineKeyboardMarkup:
    """Стандартная клавиатура нового лота."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔗 Открыть лот", url=lot.url),
                InlineKeyboardButton("📷 Ещё фото", callback_data=f"photos:{lot.id}"),
            ],
            [
                InlineKeyboardButton("🔕 Игнорировать", callback_data=f"ignore:{lot.id}"),
                InlineKeyboardButton("⏰ Напомнить", callback_data=f"remind:{lot.id}"),
            ],
        ]
    )


def _kb_ignored(lot_id: int) -> InlineKeyboardMarkup:
    """После «Игнорировать» — единственная кнопка для отмены (T-208)."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Игнорируется · отменить", callback_data=f"unignore_quick:{lot_id}"
                )
            ]
        ]
    )


def _kb_remind_submenu(lot_id: int) -> InlineKeyboardMarkup:
    """Подменю выбора времени напоминания (T-210)."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🕐 За 1 час", callback_data=f"remind1h:{lot_id}"),
                InlineKeyboardButton("⏰ За 15 минут", callback_data=f"remind15m:{lot_id}"),
            ],
            [InlineKeyboardButton("← Назад", callback_data=f"remind_back:{lot_id}")],
        ]
    )


async def _safe_edit_keyboard(query: Any, markup: InlineKeyboardMarkup | None) -> None:
    """Edit reply markup, swallowing 'Message is not modified' errors."""
    try:
        await query.edit_message_reply_markup(reply_markup=markup)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            log.warning("callback.edit_failed", error=str(exc))


async def callback_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Inline button callbacks for new lots and reminders.

    Actions: ignore, unignore_quick, photos, remind, remind1h, remind15m, remind_back, remind15.
    """
    if not _is_owner(update):
        return
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()
    action, _, arg = query.data.partition(":")
    try:
        lot_id = int(arg)
    except ValueError:
        return

    if action == "ignore":
        await _handle_ignore(query, lot_id)
    elif action == "unignore_quick":
        await _handle_unignore_quick(query, lot_id)
    elif action == "photos":
        await _handle_photos(query, lot_id)
    elif action == "remind":
        await _safe_edit_keyboard(query, _kb_remind_submenu(lot_id))
    elif action == "remind_back":
        await _handle_remind_back(query, lot_id)
    elif action == "remind1h":
        await _handle_remind_create(query, lot_id, kind="manual_1h", delta=timedelta(hours=1))
    elif action in ("remind15m", "remind15"):
        await _handle_remind_create(query, lot_id, kind="manual_15m", delta=timedelta(minutes=15))


async def _handle_ignore(query: Any, lot_id: int) -> None:
    with session_scope() as session:
        lot = session.get(Lot, lot_id)
        if lot is None:
            await query.answer("Лот не найден.", show_alert=True)
            return
        lot.ignored = True
    await query.answer("Лот скрыт.", show_alert=False)
    await _safe_edit_keyboard(query, _kb_ignored(lot_id))


async def _handle_unignore_quick(query: Any, lot_id: int) -> None:
    with session_scope() as session:
        lot = session.get(Lot, lot_id)
        if lot is None:
            await query.answer("Лот не найден.", show_alert=True)
            return
        lot.ignored = False
        session.expunge(lot)
    await query.answer("Возвращён в мониторинг.", show_alert=False)
    await _safe_edit_keyboard(query, _kb_default(lot))


async def _handle_remind_back(query: Any, lot_id: int) -> None:
    with session_scope() as session:
        lot = session.get(Lot, lot_id)
        if lot is None:
            await query.answer("Лот не найден.", show_alert=True)
            return
        session.expunge(lot)
    await _safe_edit_keyboard(query, _kb_default(lot))


async def _handle_remind_create(query: Any, lot_id: int, *, kind: str, delta: timedelta) -> None:
    fire_at = datetime.now(UTC).replace(tzinfo=None) + delta
    with session_scope() as session:
        lot = session.get(Lot, lot_id)
        if lot is None:
            await query.answer("Лот не найден.", show_alert=True)
            return
        session.add(Reminder(lot_id=lot_id, kind=kind, fire_at=fire_at, fired=False))
        session.expunge(lot)

    tz = ZoneInfo(get_runtime_config().notifications.display_timezone)
    local = fire_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    await query.answer(f"⏰ Напомню в {local:%H:%M} MSK", show_alert=False)
    await _safe_edit_keyboard(query, _kb_default(lot))


async def _handle_photos(query: Any, lot_id: int) -> None:
    import json

    with session_scope() as session:
        lot = session.get(Lot, lot_id)
        if lot is None:
            await query.answer("Лот не найден.", show_alert=True)
            return
        images_raw = lot.images_json
        chat_id = query.message.chat_id if query.message else None

    if chat_id is None:
        return
    if not images_raw:
        await query.answer("Других фото нет.", show_alert=False)
        return
    try:
        images = json.loads(images_raw)
    except json.JSONDecodeError:
        await query.answer("Не удалось разобрать список фото.", show_alert=True)
        return
    # First image is the cover already shown — send up to 9 remaining (Telegram cap = 10).
    extras = images[1:10] if len(images) > 1 else []
    if not extras:
        await query.answer("Других фото нет.", show_alert=False)
        return
    await query.answer(f"Загружаю {len(extras)} фото…", show_alert=False)
    media = [InputMediaPhoto(media=url) for url in extras]
    bot = query.get_bot()
    try:
        await bot.send_media_group(chat_id=chat_id, media=media)
    except Exception as exc:
        log.warning("callback.photos_failed", lot_id=lot_id, error=str(exc))
        await query.answer("Не удалось загрузить фото.", show_alert=True)


def _format_ago(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    if total < 60:
        return f"{total} с назад"
    if total < 3600:
        return f"{total // 60} мин назад"
    if total < 86400:
        return f"{total // 3600} ч назад"
    return f"{total // 86400} д назад"


def _format_until(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    if total < 60:
        return f"{total} с"
    if total < 3600:
        return f"{total // 60} мин"
    if total < 86400:
        hours = total // 3600
        mins = (total % 3600) // 60
        return f"{hours}ч {mins:02d}м" if mins else f"{hours}ч"
    days = total // 86400
    hours = (total % 86400) // 3600
    return f"{days}д {hours}ч" if hours else f"{days}д"


def register_handlers(app: Application[Any, Any, Any, Any, Any, Any]) -> None:
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("sources", cmd_sources))
    app.add_handler(CommandHandler("filters", cmd_filters))
    app.add_handler(CommandHandler("available", cmd_available))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("last", cmd_last))
    app.add_handler(CommandHandler("unignore", cmd_unignore))
    app.add_handler(MessageHandler(filters.COMMAND & filters.Regex(r"^/lot_\d+"), cmd_lot_dynamic))
    app.add_handler(CallbackQueryHandler(callback_button))
