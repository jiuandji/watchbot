"""Parser tests for WatchCollectingScraper (T-300).

The HTML fragments mirror the real `/for-sale/<slug>` markup where every lot
field lives as a `data-auction-*` attribute on a single container.
"""

from __future__ import annotations

from src.sources.watchcollecting import _parse_lot

_LIVE_HTML = """
<html><body>
<div data-channel="auctions"
     data-auction-id="87295"
     data-auction-saleFormat="auction"
     data-auction-stage="live"
     data-auction-lotType="watch"
     data-auction-stage-end="2026-04-29 14:55:00"
     data-auction-auction-end=""
     data-auction-main-img-url="https://images.watchcollecting.com/085764/MAIN-TUDOR.jpg"
     data-auction-title="1990s Tudor Oysterdate Chronograph"
     data-auction-current-bid="1800"
     data-auction-currency-code="gbp"
     data-auction-bids="1"
     data-auction-priceSold=""
     data-auction-date-sold=""
     data-auction-make="Tudor"
     data-auction-model="Oysterdate Chrono"
     data-auction-modelyear="1990s"
     data-auction-area-name="London"
     data-auction-country-code="GB">
</div>
</body></html>
"""

_SOLD_HTML = """
<div data-auction-id="56692"
     data-auction-stage="ended"
     data-auction-title="2023 ROLEX SUBMARINER"
     data-auction-make="Rolex"
     data-auction-model="Submariner"
     data-auction-priceSold="10250"
     data-auction-date-sold="2023-09-01 15:05:04"
     data-auction-country-code="GB"></div>
"""

_COMING_SOON_HTML = """
<div data-auction-id="90001"
     data-auction-stage="comingsoon"
     data-auction-title="2024 Rolex Daytona"
     data-auction-make="Rolex"
     data-auction-model="Daytona"
     data-auction-modelyear="2024"
     data-auction-main-img-url=""
     data-auction-country-code="DE"
     data-auction-area-name="Berlin"
     data-auction-currency-code="eur"
     data-auction-current-bid=""
     data-auction-priceSold=""
     data-auction-date-sold=""></div>
"""


def test_parse_live_lot() -> None:
    lot = _parse_lot(
        "https://watchcollecting.com/for-sale/1990s-tudor-oysterdate-chronograph",
        "1990s-tudor-oysterdate-chronograph",
        _LIVE_HTML,
    )
    assert lot is not None
    assert lot.source == "watchcollecting"
    assert lot.source_lot_id == "87295"
    assert "Tudor" in lot.title
    assert lot.model == "Oysterdate Chrono"
    assert lot.seller_country_raw == "GB"
    assert lot.seller_city == "London"
    assert lot.current_bid == 1800.0
    assert lot.currency == "GBP"
    assert lot.auction_end_at == "2026-04-29T14:55:00Z"
    assert lot.images == [
        "https://images.watchcollecting.com/085764/MAIN-TUDOR.jpg"
    ]


def test_parse_sold_lot_returns_none() -> None:
    assert (
        _parse_lot(
            "https://watchcollecting.com/for-sale/2023-rolex-submariner-9",
            "2023-rolex-submariner-9",
            _SOLD_HTML,
        )
        is None
    )


def test_parse_comingsoon_lot_is_accepted() -> None:
    lot = _parse_lot(
        "https://watchcollecting.com/for-sale/2024-rolex-daytona-1",
        "2024-rolex-daytona-1",
        _COMING_SOON_HTML,
    )
    assert lot is not None
    assert lot.source_lot_id == "90001"
    assert lot.year == 2024
    assert lot.seller_country_raw == "DE"
    assert lot.currency == "EUR"
    assert lot.current_bid is None
    assert lot.images == []


def test_parse_missing_id_returns_none() -> None:
    assert _parse_lot("u", "s", "<div>no attrs</div>") is None
