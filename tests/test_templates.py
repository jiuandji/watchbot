"""Message rendering (дизайн §3)."""

from __future__ import annotations

from datetime import datetime

from src.models import Lot
from src.templates import render_new_lot, render_reminder_2h, render_reminder_24h


def _lot(**overrides) -> Lot:  # type: ignore[no-untyped-def]
    base = {
        "source": "catawiki",
        "source_lot_id": "1",
        "url": "https://example.com/1",
        "brand": "Rolex",
        "model": "Submariner",
        "reference": "16610",
        "year": 2003,
        "title": "Rolex Submariner 16610",
        "description": "Original dial, unpolished case. Full set.",
        "seller_country": "DE",
        "seller_city": None,
        "estimate_low": 8500.0,
        "estimate_high": 12000.0,
        "current_bid": None,
        "currency": "EUR",
        "images_json": None,
        "auction_end_at": None,
        "raw_json": "{}",
        "first_seen_at": datetime(2026, 4, 20, 10, 0),
        "last_checked_at": datetime(2026, 4, 20, 10, 0),
        "notified": False,
        "ignored": False,
    }
    base.update(overrides)
    return Lot(**base)


def test_render_new_lot_with_estimate() -> None:
    out = render_new_lot(_lot())
    assert "Rolex Submariner (Ref. 16610)" in out
    assert "€8" in out and "12" in out
    assert "(эстимейт)" in out
    assert "🇩🇪" in out
    assert "Catawiki" in out


def test_render_new_lot_with_current_bid_wins_over_estimate() -> None:
    out = render_new_lot(_lot(current_bid=9500.0))
    assert "текущая ставка" in out
    assert "эстимейт" not in out


def test_render_new_lot_escrapalia_has_warning() -> None:
    out = render_new_lot(_lot(source="escrapalia"))
    assert "конфискат" in out
    assert "Escrapalia" in out


def test_render_new_lot_no_price() -> None:
    out = render_new_lot(_lot(estimate_low=None, estimate_high=None, current_bid=None))
    assert "Цена не указана" in out


def test_render_new_lot_unknown_country() -> None:
    out = render_new_lot(_lot(seller_country=None))
    assert "не указана" in out


def test_reminder_24h_shows_price_delta() -> None:
    out = render_reminder_24h(_lot(current_bid=9200.0), previous_price=8500.0)
    assert "До закрытия 24 часа" in out
    assert "было" in out
    # Description must not appear.
    assert "Original dial" not in out


def test_reminder_2h_minimal() -> None:
    out = render_reminder_2h(_lot(current_bid=11500.0))
    assert "До закрытия 2 часа" in out
    assert "Original dial" not in out


def test_render_description_truncation() -> None:
    long = "x" * 500
    out = render_new_lot(_lot(description=long))
    # Truncated to 250 chars with ellipsis.
    assert "…" in out


def test_description_html_stripped() -> None:
    out = render_new_lot(_lot(description="<b>Bold</b> and <script>evil()</script>"))
    assert "<script>" not in out
    assert "Bold" in out
