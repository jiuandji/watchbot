"""Filter engine (ТЗ FR-07)."""

from __future__ import annotations

import json
from typing import Any

from src.filter_engine import evaluate
from src.normalize import RawLot


def _raw(**overrides: Any) -> RawLot:
    defaults: dict[str, Any] = {
        "source": "catawiki",
        "source_lot_id": "123",
        "url": "https://example.com/lot/123",
        "title": "Rolex Submariner 16610",
        "raw_json": "{}",
        "description": "Original dial, unpolished case.",
        "seller_country_raw": "Germany",
    }
    defaults.update(overrides)
    return RawLot(**defaults)


def test_accept_whitelist_brand_and_country() -> None:
    decision = evaluate(_raw())
    assert decision.accepted
    assert decision.brand == "Rolex"
    assert decision.country == "DE"


def test_reject_unknown_brand() -> None:
    decision = evaluate(_raw(title="Casio G-Shock"))
    assert not decision.accepted
    assert "brand not detected" in decision.reason


def test_reject_blacklist_country_gb() -> None:
    decision = evaluate(_raw(seller_country_raw="United Kingdom"))
    assert not decision.accepted
    assert decision.country == "GB"
    assert "blacklist" in decision.reason.lower()


def test_reject_blacklist_country_us() -> None:
    decision = evaluate(_raw(seller_country_raw="USA"))
    assert not decision.accepted
    assert decision.country == "US"


def test_city_fallback_accepts() -> None:
    decision = evaluate(
        _raw(seller_country_raw=None, seller_city="Berlin")
    )
    assert decision.accepted
    assert decision.country == "DE"


def test_reject_when_country_unresolvable() -> None:
    decision = evaluate(_raw(seller_country_raw=None, seller_city=None))
    assert not decision.accepted
    assert "country" in decision.reason


def test_ebay_rejects_on_anti_fake_keyword() -> None:
    decision = evaluate(
        _raw(source="ebay", description="Rolex homage, excellent quality replica parts")
    )
    assert not decision.accepted
    assert "anti-fake" in decision.reason


def test_ebay_rejects_on_low_feedback() -> None:
    raw = _raw(
        source="ebay",
        raw_json=json.dumps({"feedback_score": 50, "feedback_percent": 99.5}),
    )
    decision = evaluate(raw)
    assert not decision.accepted
    assert "feedback_score" in decision.reason


def test_ebay_rejects_on_low_percent() -> None:
    raw = _raw(
        source="ebay",
        raw_json=json.dumps({"feedback_score": 500, "feedback_percent": 95.0}),
    )
    decision = evaluate(raw)
    assert not decision.accepted
    assert "feedback_percent" in decision.reason


def test_ebay_accepts_good_seller() -> None:
    raw = _raw(
        source="ebay",
        raw_json=json.dumps({"feedback_score": 500, "feedback_percent": 99.5}),
    )
    decision = evaluate(raw)
    assert decision.accepted


def test_ebay_rejects_when_seller_info_missing() -> None:
    # Without seller rep fields in raw_json we can't trust eBay lots — reject.
    decision = evaluate(_raw(source="ebay", raw_json="{}"))
    assert not decision.accepted
    assert "seller reputation" in decision.reason
