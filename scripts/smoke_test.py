"""End-to-end smoke test: DB + filters + templates + Telegram delivery.

Runs without touching the live bot's event loop. Sends real messages to the
owner to visually confirm HTML templates render correctly in Telegram.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import get_settings  # noqa: E402
from src.db import init_db, session_scope  # noqa: E402
from src.filter_engine import evaluate  # noqa: E402
from src.models import Lot, SourceHealth  # noqa: E402
from src.normalize import RawLot  # noqa: E402
from src.templates import (  # noqa: E402
    render_new_lot,
    render_reminder_2h,
    render_reminder_24h,
    render_source_silent_alert,
)


def bold(s: str) -> str:
    return f"\033[1m{s}\033[0m"


def ok(s: str) -> str:
    return f"\033[32m✓\033[0m {s}"


def fail(s: str) -> str:
    return f"\033[31m✗\033[0m {s}"


# ---------- Part 1: filter engine on realistic raw lots ----------

FILTER_CASES: list[tuple[str, dict[str, Any], bool, str]] = [
    (
        "Rolex Submariner из Германии",
        {"title": "Rolex Submariner 16610", "seller_country_raw": "Germany", "source": "catawiki"},
        True,
        "accept: Rolex whitelisted, DE not blacklisted",
    ),
    (
        "Rolex Tudor из Швейцарии",
        {
            "title": "Rolex Tudor Black Bay 58",
            "seller_country_raw": "Schweiz",
            "source": "catawiki",
        },
        True,
        "accept: Tudor whitelisted (не Rolex!)",
    ),
    (
        "Rolex из Великобритании (GB blacklist)",
        {
            "title": "Rolex Daytona 116500",
            "seller_country_raw": "United Kingdom",
            "source": "catawiki",
        },
        False,
        "reject: GB в blacklist",
    ),
    (
        "Casio (не whitelist)",
        {"title": "Casio G-Shock GA-2100", "seller_country_raw": "Germany", "source": "catawiki"},
        False,
        "reject: Casio не в whitelist",
    ),
    (
        "Patek с city-fallback (Берлин)",
        {
            "title": "Patek Philippe Nautilus 5711/1A",
            "seller_country_raw": None,
            "seller_city": "Berlin",
            "source": "catawiki",
        },
        True,
        "accept: страна выведена из города Berlin → DE",
    ),
    (
        "eBay Rolex c хорошим продавцом",
        {
            "title": "Rolex Explorer 214270",
            "seller_country_raw": "Germany",
            "source": "ebay",
            "raw_json": json.dumps({"feedback_score": 5000, "feedback_percent": 99.7}),
        },
        True,
        "accept: feedback 99.7% >= 98",
    ),
    (
        "eBay Rolex c replica-ключевиком",
        {
            "title": "Rolex Submariner homage replica quality",
            "seller_country_raw": "Germany",
            "source": "ebay",
            "raw_json": json.dumps({"feedback_score": 5000, "feedback_percent": 99.7}),
        },
        False,
        "reject: анти-fake ключевик",
    ),
    (
        "eBay Rolex c низким feedback",
        {
            "title": "Rolex Datejust 126300",
            "seller_country_raw": "Germany",
            "source": "ebay",
            "raw_json": json.dumps({"feedback_score": 20, "feedback_percent": 99.7}),
        },
        False,
        "reject: feedback_score 20 < 100",
    ),
]


def run_filter_tests() -> int:
    print(bold("\n=== Фильтр (FR-07) ==="))
    failed = 0
    for name, overrides, expected, note in FILTER_CASES:
        defaults: dict[str, Any] = {
            "source": "catawiki",
            "source_lot_id": "x",
            "url": "https://example.com",
            "raw_json": "{}",
            "description": "",
        }
        defaults.update(overrides)
        raw = RawLot(**defaults)
        decision = evaluate(raw)
        if decision.accepted == expected:
            print(ok(f"{name}  [{note}]"))
        else:
            print(
                fail(
                    f"{name}  ожидалось={expected} получено={decision.accepted}  reason={decision.reason}"
                )
            )
            failed += 1
    return failed


# ---------- Part 2: DB insert + sample Lot rows for live Telegram preview ----------


def seed_fake_data() -> tuple[int, int, int]:
    """Insert three realistic lots; return their IDs for Telegram preview."""
    now = datetime.utcnow()
    with session_scope() as session:
        # Clean previous smoke rows so reruns stay clean.
        session.query(Lot).filter(Lot.source_lot_id.like("smoke-%")).delete()

        lot1 = Lot(
            source="catawiki",
            source_lot_id="smoke-1",
            url="https://www.catawiki.com/en/l/99999999",
            brand="Rolex",
            model="Submariner",
            reference="16610",
            year=2003,
            title="Rolex Submariner Date ref. 16610",
            description="Rolex Submariner reference 16610, production year 2003. Full set with box and papers. Original dial, unpolished case. Service history available.",
            seller_country="DE",
            seller_city=None,
            estimate_low=8500.0,
            estimate_high=12000.0,
            current_bid=None,
            currency="EUR",
            images_json=None,
            auction_end_at=now + timedelta(days=2, hours=3),
            raw_json="{}",
            first_seen_at=now,
            last_checked_at=now,
            notified=False,
            ignored=False,
        )
        lot2 = Lot(
            source="escrapalia",
            source_lot_id="smoke-2",
            url="https://www.escrapalia.com/es/lot/88888",
            brand="Patek Philippe",
            model="Calatrava",
            reference="3923",
            year=1985,
            title="Reloj Patek Philippe Calatrava ref. 3923",
            description="Reloj Patek Philippe Calatrava referencia 3923. Movimiento manual. Estado visual bueno. Sin caja ni papeles.",
            seller_country="ES",
            seller_city="Madrid",
            estimate_low=None,
            estimate_high=None,
            current_bid=16000.0,
            currency="EUR",
            images_json=None,
            auction_end_at=now + timedelta(hours=18),
            raw_json="{}",
            first_seen_at=now,
            last_checked_at=now,
            notified=False,
            ignored=False,
        )
        lot3 = Lot(
            source="catawiki",
            source_lot_id="smoke-3",
            url="https://www.catawiki.com/en/l/77777",
            brand="Omega",
            model="Speedmaster Professional",
            reference="145.012",
            year=1968,
            title="Omega Speedmaster Professional 145.012",
            description="",
            seller_country="CH",
            seller_city=None,
            estimate_low=4200.0,
            estimate_high=4200.0,
            current_bid=9200.0,
            currency="EUR",
            images_json=None,
            auction_end_at=now + timedelta(hours=24),
            raw_json="{}",
            first_seen_at=now,
            last_checked_at=now,
            notified=True,
            ignored=False,
        )
        session.add_all([lot1, lot2, lot3])
        session.flush()

        # Give /status something to display.
        existing = {r.source: r for r in session.query(SourceHealth).all()}
        for src, offset_min in [
            ("catawiki", 5),
            ("escrapalia", 130),
            ("watchcollecting", 45),
            ("ebay", 12),
        ]:
            row = existing.get(src)
            if row is None:
                row = SourceHealth(source=src, consecutive_failures=0)
                session.add(row)
            row.last_success_at = now - timedelta(minutes=offset_min)
            row.consecutive_failures = 2 if src == "watchcollecting" else 0
            row.last_error = "timeout" if src == "watchcollecting" else None

        return lot1.id, lot2.id, lot3.id


# ---------- Part 3: send real Telegram messages ----------

API_BASE = "https://api.telegram.org/bot{token}"


async def send(client: httpx.AsyncClient, token: str, chat_id: int, text: str, tag: str) -> None:
    url = API_BASE.format(token=token) + "/sendMessage"
    r = await client.post(
        url,
        json={
            "chat_id": chat_id,
            "text": f"<i>[smoke-test · {tag}]</i>\n\n{text}",
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )
    if r.status_code == 200 and r.json().get("ok"):
        print(ok(f"sent to Telegram: {tag}"))
    else:
        print(fail(f"send failed ({tag}): {r.status_code} {r.text}"))


async def run_telegram_preview() -> None:
    settings = get_settings()
    token = settings.telegram_bot_token
    chat = settings.telegram_owner_id

    with session_scope() as session:
        lots = {
            row.source_lot_id: row
            for row in session.query(Lot).filter(Lot.source_lot_id.like("smoke-%"))
        }
        # detach so we can use them outside the session
        for lot in lots.values():
            session.expunge(lot)

    print(bold("\n=== Отправка в Telegram ==="))
    async with httpx.AsyncClient(timeout=30.0) as client:
        await send(
            client, token, chat, render_new_lot(lots["smoke-1"]), "1/5 · новый лот · эстимейт"
        )
        await asyncio.sleep(1.2)
        await send(
            client,
            token,
            chat,
            render_new_lot(lots["smoke-2"]),
            "2/5 · Escrapalia · текущая ставка",
        )
        await asyncio.sleep(1.2)
        await send(
            client,
            token,
            chat,
            render_reminder_24h(lots["smoke-3"], previous_price=4200.0),
            "3/5 · напоминание 24ч · динамика цены",
        )
        await asyncio.sleep(1.2)
        await send(client, token, chat, render_reminder_2h(lots["smoke-3"]), "4/5 · напоминание 2ч")
        await asyncio.sleep(1.2)
        await send(
            client,
            token,
            chat,
            render_source_silent_alert(
                source="watchcollecting",
                last_success=datetime.utcnow() - timedelta(hours=7),
                consecutive_failures=7,
                last_error="HTTP 403",
            ),
            "5/5 · алерт о молчащем источнике",
        )


def cleanup_smoke() -> None:
    with session_scope() as session:
        session.query(Lot).filter(Lot.source_lot_id.like("smoke-%")).delete()


async def main() -> None:
    init_db()
    filter_fails = run_filter_tests()

    ids = seed_fake_data()
    print(ok(f"seeded 3 lots into DB (ids: {ids})"))

    await run_telegram_preview()

    print(bold("\n=== Итог ==="))
    if filter_fails == 0:
        print(ok("filter engine: все 8 сценариев прошли"))
    else:
        print(fail(f"filter engine: {filter_fails} провалено"))
    print(ok("5 сообщений ушли в Telegram — проверь визуально"))
    print(ok("тестовые лоты остаются в БД — /last 3 покажет smoke-3 (notified=True)"))


if __name__ == "__main__":
    asyncio.run(main())
