"""Brand + country + reference extraction (ТЗ FR-05, FR-06)."""

from __future__ import annotations

import pytest

from src.normalize import (
    detect_brand,
    extract_reference,
    extract_year,
    normalize_country,
    resolve_country,
)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Rolex Submariner 16610", "Rolex"),
        ("Omega Speedmaster Professional", "Omega"),
        ("OMEGA SEAMASTER", "Omega"),
        ("Patek Philippe Nautilus 5711", "Patek Philippe"),
        ("Vacheron Constantin Overseas", "Vacheron Constantin"),
        ("A. Lange & Söhne Datograph", "A. Lange & Söhne"),
        ("A. Lange & Sohne Datograph", "A. Lange & Söhne"),
        ("Parmigiani Fleurier Tonda", "Parmigiani Fleurier"),
        ("Parmiggiani Tonda 1950", "Parmigiani Fleurier"),
        ("Bovet 1822 Amadeo", "Bovet"),
        ("A. Lange & Söhne", "A. Lange & Söhne"),
    ],
)
def test_detect_brand(text: str, expected: str) -> None:
    assert detect_brand(text) == expected


def test_detect_brand_tudor_wins_over_rolex() -> None:
    # ТЗ FR-05: "Rolex Tudor" должно нормализоваться в Tudor, не в Rolex.
    assert detect_brand("Rolex Tudor Black Bay 58") == "Tudor"


def test_detect_brand_none_when_no_match() -> None:
    assert detect_brand("Casio G-Shock", "Seiko 5 Sports") is None


def test_detect_brand_accepts_multiple_texts() -> None:
    assert detect_brand("Watch auction", "Original Breguet Marine") == "Breguet"


@pytest.mark.parametrize(
    "value,iso",
    [
        ("DE", "DE"),
        ("Germany", "DE"),
        ("Deutschland", "DE"),
        ("Германия", "DE"),
        ("CHE", "CH"),
        ("Schweiz", "CH"),
        ("Türkiye", "TR"),
        ("united kingdom", "GB"),
        ("USA", "US"),
    ],
)
def test_normalize_country(value: str, iso: str) -> None:
    assert normalize_country(value) == iso


def test_normalize_country_unknown() -> None:
    assert normalize_country("Atlantis") is None
    assert normalize_country(None) is None


def test_resolve_country_prefers_country() -> None:
    assert resolve_country(country="Germany", city="London") == "DE"


def test_resolve_country_city_fallback() -> None:
    # Berlin is in the city_to_country YAML.
    assert resolve_country(country=None, city="Berlin") == "DE"


def test_extract_year() -> None:
    assert extract_year("Rolex Submariner 16610, circa 2003") == 2003
    assert extract_year("no year here") is None
    assert extract_year("Old 1890 watch") is None  # outside 1950–2039


def test_extract_reference_rolex() -> None:
    assert extract_reference("Rolex", "Rolex Submariner ref. 16610LN") == "16610LN"


def test_extract_reference_patek_composite() -> None:
    assert extract_reference("Patek Philippe", "Nautilus 5711/1A") == "5711/1A"


def test_extract_reference_unknown_brand() -> None:
    assert extract_reference("Casio", "G-Shock 5600") is None


def test_extract_reference_none_input() -> None:
    assert extract_reference(None, "anything") is None
    assert extract_reference("Rolex", None) is None
