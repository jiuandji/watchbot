"""Parser tests for CatawikiScraper (T-200).

Fixture HTML mirrors a real /en/l/<id>-<slug> page: a tiny wrapper around the
SSR'd `__NEXT_DATA__` JSON blob that carries the lot's specs, seller, bids
and auction window.
"""

from __future__ import annotations

import json
from typing import Any

from src.sources.catawiki import _parse_lot_detail


def _page(next_data: dict[str, Any]) -> str:
    payload = json.dumps(next_data)
    return (
        f'<html><body>'
        f'<script id="__NEXT_DATA__" type="application/json">{payload}</script>'
        f'</body></html>'
    )


def _live_page(**overrides: Any) -> str:
    ldd: dict[str, Any] = {
        "lotTitle": "Rolex - Datejust - 178384 - Women - 2018",
        "lotSubtitle": "Automatic - Steel",
        "description": "Movement Automatic ...",
        "open": True,
        "isClosed": False,
        "specifications": [
            {"name": "Brand", "value": "Rolex"},
            {"name": "Model", "value": "Datejust"},
            {"name": "Reference number", "value": "178384"},
            {"name": "Year", "value": "2018"},
        ],
        "sellerInfo": {
            "address": {"country": {"shortCode": "ro", "name": "Romania"}},
            "score": {"score": 100},
        },
        "images": [
            {"large": "https://img/1-large.jpg", "medium": "https://img/1-med.jpg"},
            {"large": "https://img/2-large.jpg"},
        ],
    }
    ldd.update(overrides.pop("ldd", {}))
    nd: dict[str, Any] = {
        "props": {
            "pageProps": {
                "lotDetailsData": ldd,
                "auction": {"closeAt": "2026-04-25T12:00:00Z", "status": "open_now"},
                "biddingBlockResponse": {
                    "localizedCurrentBidAmount": {"EUR": 4000, "USD": 4713, "GBP": 3480},
                },
            }
        }
    }
    for k, v in overrides.items():
        nd["props"]["pageProps"][k] = v
    return _page(nd)


def test_parse_live_lot() -> None:
    lot = _parse_lot_detail(
        "https://www.catawiki.com/en/l/103141256-rolex-datejust-178384-women-2018",
        "103141256",
        _live_page(),
    )
    assert lot is not None
    assert lot.source == "catawiki"
    assert lot.source_lot_id == "103141256"
    assert "Rolex" in lot.title
    assert lot.model == "Datejust"
    assert lot.reference == "178384"
    assert lot.year == 2018
    assert lot.seller_country_raw == "RO"
    assert lot.current_bid == 4000.0
    assert lot.currency == "EUR"
    assert lot.auction_end_at == "2026-04-25T12:00:00Z"
    assert lot.images == ["https://img/1-large.jpg", "https://img/2-large.jpg"]


def test_parse_closed_lot_returns_none() -> None:
    assert _parse_lot_detail("u", "1", _live_page(ldd={"isClosed": True})) is None


def test_parse_lot_without_open_flag_returns_none() -> None:
    assert _parse_lot_detail("u", "1", _live_page(ldd={"open": False})) is None


def test_parse_lot_with_period_year_fallback() -> None:
    page = _live_page(
        ldd={
            "specifications": [
                {"name": "Brand", "value": "Tudor"},
                {"name": "Period", "value": "1990-1999"},
            ]
        }
    )
    lot = _parse_lot_detail("u", "99", page)
    assert lot is not None
    assert lot.year == 1990


def test_parse_bad_html_returns_none() -> None:
    assert _parse_lot_detail("u", "1", "<html>no next data here</html>") is None
