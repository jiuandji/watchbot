"""Parser tests for EscrapaliaScraper (T-400).

Fixtures mirror the JSON shape returned by
`https://api.escrapalia.com/api/web/batch/detail?id=<uuid>`.
"""

from __future__ import annotations

from typing import Any

from src.sources.escrapalia import _parse_detail


def _detail(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "7a8b0598-926e-4a7e-8d34-7f52fb2bdbb2",
        "hash": "reloj-omega-bolsillo-plateado-202604151157507887",
        "name": "Reloj Omega de bolsillo plateado 1952",
        "description": "<p>Reloj Omega plateado, <b>funciona</b>.</p>",
        "isAuctionActive": True,
        "lastBid": 1500.0,
        "bidCount": 4,
        "currencyType": 0,
        "endDate": "2026-05-14T10:07:00+00:00",
        "location": {
            "country": "España",
            "city": "Madrid",
            "countryISO2": "ES",
        },
        "carrousel": [
            {"url": "https://img/1.png", "order": 0},
            {"url": "https://img/2.jpg", "order": 1},
        ],
        "batchReference": "AYU0_325_004_0568",
        "categoryName": "Elementos Singulares",
        "eventHash": "joyeria-relojeria",
    }
    base.update(overrides)
    return base


def test_parse_live_lot() -> None:
    lot = _parse_detail(_detail())
    assert lot is not None
    assert lot.source == "escrapalia"
    assert lot.source_lot_id == "7a8b0598-926e-4a7e-8d34-7f52fb2bdbb2"
    assert lot.url == (
        "https://www.escrapalia.com/es/lote/"
        "reloj-omega-bolsillo-plateado-202604151157507887"
    )
    assert lot.title == "Reloj Omega de bolsillo plateado 1952"
    assert lot.current_bid == 1500.0
    assert lot.currency == "EUR"
    assert lot.year == 1952
    assert lot.seller_country_raw == "ES"
    assert lot.seller_city == "Madrid"
    assert lot.auction_end_at == "2026-05-14T10:07:00+00:00"
    assert lot.images == ["https://img/1.png", "https://img/2.jpg"]
    assert lot.reference == "AYU0_325_004_0568"
    assert lot.description == "Reloj Omega plateado, funciona ."


def test_parse_inactive_lot_returns_none() -> None:
    assert _parse_detail(_detail(isAuctionActive=False)) is None


def test_parse_missing_id_returns_none() -> None:
    assert _parse_detail(_detail(id=None)) is None


def test_parse_zero_bid_has_no_currency() -> None:
    lot = _parse_detail(_detail(lastBid=0))
    assert lot is not None
    assert lot.current_bid is None
    assert lot.currency is None


def test_parse_uses_description_for_year() -> None:
    lot = _parse_detail(
        _detail(
            name="Reloj Omega de bolsillo plateado",
            description="<p>Fabricado en 1978, pieza original.</p>",
        )
    )
    assert lot is not None
    assert lot.year == 1978
