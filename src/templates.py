"""HTML message rendering. Mirrors дизайн/03_message_design.md."""

from __future__ import annotations

import html
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import get_runtime_config
from .models import Lot

# ISO-2 → flag emoji + Russian name.
COUNTRY_DISPLAY: dict[str, tuple[str, str]] = {
    "DE": ("🇩🇪", "Германия"),
    "CH": ("🇨🇭", "Швейцария"),
    "FR": ("🇫🇷", "Франция"),
    "IT": ("🇮🇹", "Италия"),
    "ES": ("🇪🇸", "Испания"),
    "NL": ("🇳🇱", "Нидерланды"),
    "BE": ("🇧🇪", "Бельгия"),
    "AT": ("🇦🇹", "Австрия"),
    "PT": ("🇵🇹", "Португалия"),
    "DK": ("🇩🇰", "Дания"),
    "SE": ("🇸🇪", "Швеция"),
    "NO": ("🇳🇴", "Норвегия"),
    "FI": ("🇫🇮", "Финляндия"),
    "IE": ("🇮🇪", "Ирландия"),
    "CZ": ("🇨🇿", "Чехия"),
    "PL": ("🇵🇱", "Польша"),
    "HU": ("🇭🇺", "Венгрия"),
    "GR": ("🇬🇷", "Греция"),
    "LU": ("🇱🇺", "Люксембург"),
    "RO": ("🇷🇴", "Румыния"),
}

SOURCE_DISPLAY: dict[str, str] = {
    "catawiki": "Catawiki",
    "escrapalia": "Escrapalia",
    "watchcollecting": "WatchCollecting",
    "ebay": "eBay",
}

CURRENCY_SYMBOL: dict[str, str] = {
    "EUR": "€",
    "USD": "$",
    "GBP": "£",
    "CHF": "CHF ",
}

RU_MONTHS = [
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

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _fmt_price(value: float, currency: str | None) -> str:
    sym = CURRENCY_SYMBOL.get((currency or "").upper(), "")
    # Thin non-breaking space (U+202F) for groups — Telegram renders it reliably.
    grouped = f"{round(value):,}".replace(",", " ")
    return f"{sym}{grouped}" if sym else f"{grouped} {currency or ''}".strip()


def _price_line(lot: Lot) -> str:
    if lot.current_bid is not None:
        return f"{_fmt_price(lot.current_bid, lot.currency)} (текущая ставка)"
    if lot.estimate_low is not None and lot.estimate_high is not None:
        low = _fmt_price(lot.estimate_low, lot.currency)
        high = _fmt_price(lot.estimate_high, lot.currency).lstrip("€$£ ")
        return f"{low}–{high} (эстимейт)"
    if lot.estimate_low is not None:
        return f"{_fmt_price(lot.estimate_low, lot.currency)} (эстимейт)"
    return "Цена не указана"


def _country_line(lot: Lot) -> str:
    if not lot.seller_country:
        return "❓ не указана"
    flag, name = COUNTRY_DISPLAY.get(lot.seller_country, ("🏳", lot.seller_country))
    if lot.seller_city:
        return f"{flag} {name} · {html.escape(lot.seller_city)}"
    return f"{flag} {name}"


def _source_line(lot: Lot) -> str:
    base = SOURCE_DISPLAY.get(lot.source, lot.source)
    if lot.source == "escrapalia":
        return f"{base} · ⚠️ конфискат, без бумаг"
    return base


def _end_line(lot: Lot) -> str | None:
    if lot.auction_end_at is None:
        return None
    tz = ZoneInfo(get_runtime_config().notifications.display_timezone)
    local = (
        lot.auction_end_at.astimezone(tz)
        if lot.auction_end_at.tzinfo
        else lot.auction_end_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    )
    return f"Закрытие: {local.day} {RU_MONTHS[local.month]}, {local:%H:%M} MSK"


def _link_line(lot: Lot) -> str:
    return f'🔗 <a href="{html.escape(lot.url, quote=True)}">Открыть лот на сайте</a>'


def _brand_model(lot: Lot) -> str:
    brand = lot.brand or ""
    if lot.model and lot.reference:
        return f"{brand} {lot.model} (Ref. {lot.reference})".strip()
    if lot.model:
        return f"{brand} {lot.model}".strip()
    if lot.reference:
        return f"{brand} {lot.reference}".strip()
    return brand or lot.title


def _clean_description(text: str | None, limit: int) -> str:
    if not text:
        return ""
    stripped = _TAG_RE.sub(" ", text)
    collapsed = _WS_RE.sub(" ", stripped).strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


def render_new_lot(lot: Lot) -> str:
    """Primary notification body (дизайн §3.1). Returns HTML string."""
    cfg = get_runtime_config().notifications
    lines = [
        f"🕰 <b>{html.escape(_brand_model(lot))}</b>",
        f"💰 {html.escape(_price_line(lot))}",
        f"🌍 {_country_line(lot)}",
        f"🏷 {html.escape(_source_line(lot))}",
    ]
    end = _end_line(lot)
    if end:
        lines.append(f"⏰ {html.escape(end)}")
    lines.append(_link_line(lot))

    description = _clean_description(lot.description, cfg.max_description_chars)
    body = "\n".join(lines)
    if description:
        return f"{body}\n\n{html.escape(description)}"
    return body


def render_reminder_24h(lot: Lot, previous_price: float | None = None) -> str:
    """24-hour reminder (дизайн §3.2) — no description, price delta in parens."""
    price = _price_line(lot)
    if (
        previous_price is not None
        and lot.current_bid is not None
        and lot.current_bid > previous_price
    ):
        was = _fmt_price(previous_price, lot.currency)
        price = f"{_fmt_price(lot.current_bid, lot.currency)} (было {was})"
    lines = [
        "⏰ <b>До закрытия 24 часа</b>",
        "",
        f"🕰 {html.escape(_brand_model(lot))}",
        f"💰 {html.escape(price)}",
        f"🌍 {_country_line(lot)}",
        f"🏷 {html.escape(_source_line(lot))}",
        _link_line(lot),
    ]
    return "\n".join(lines)


def render_reminder_2h(lot: Lot) -> str:
    """2-hour reminder (дизайн §3.3) — maximum reduction."""
    lines = [
        "⏰ <b>До закрытия 2 часа</b>",
        "",
        f"🕰 {html.escape(_brand_model(lot))}",
        f"💰 {html.escape(_price_line(lot))}",
        f"🌍 {_country_line(lot)}",
        f"🏷 {html.escape(_source_line(lot))}",
        _link_line(lot),
    ]
    return "\n".join(lines)


def render_manual_reminder(lot: Lot) -> str:
    """User-initiated reminder (T-210) — same compact form as 2h, with end time if known."""
    lines = [
        "⏰ <b>Напоминание о лоте</b>",
        "",
        f"🕰 {html.escape(_brand_model(lot))}",
        f"💰 {html.escape(_price_line(lot))}",
        f"🌍 {_country_line(lot)}",
        f"🏷 {html.escape(_source_line(lot))}",
        _link_line(lot),
    ]
    end = _end_line(lot)
    if end:
        lines.append(html.escape(end))
    return "\n".join(lines)


def render_error_rate_alert(
    *,
    total: int,
    failed: int,
    threshold: float,
) -> str:
    """T-405 / FR-17 — суточная доля ошибок Notifier выше порога."""
    pct = (failed / total * 100) if total else 0.0
    return (
        f"⚠️ <b>Высокий процент ошибок отправки</b>\n\n"
        f"За последние 24 часа: {failed} из {total} уведомлений завершились ошибкой "
        f"({pct:.0f}% при пороге {threshold * 100:.0f}%).\n\n"
        f"Проверь токен бота, доступность Telegram API и логи."
    )


def render_source_silent_alert(
    source: str,
    last_success: datetime | None,
    consecutive_failures: int,
    last_error: str | None,
) -> str:
    """§3.4 — source is silent for > silence_hours."""
    display = SOURCE_DISPLAY.get(source, source)
    tz = ZoneInfo(get_runtime_config().notifications.display_timezone)
    if last_success:
        local = (
            last_success.astimezone(tz)
            if last_success.tzinfo
            else last_success.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
        )
        ago_hours = int((datetime.now(tz) - local).total_seconds() // 3600)
        last_line = (
            f"Последний опрос: {local.day} {RU_MONTHS[local.month]}, "
            f"{local:%H:%M} MSK ({ago_hours} ч назад)"
        )
    else:
        last_line = "Последний опрос: никогда"

    return (
        f"⚠️ <b>Источник {html.escape(display)} молчит</b>\n\n"
        f"{html.escape(last_line)}\n"
        f"Попыток подряд: {consecutive_failures}\n"
        f"Последняя ошибка: {html.escape(last_error or '—')}\n\n"
        f"Проверь доступность сайта и логи."
    )
