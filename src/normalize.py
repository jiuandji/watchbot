"""Brand and country normalization. Implements ТЗ FR-05, FR-06."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .config import get_city_to_country

# Canonical brand → aliases. First alias is the canonical spelling.
# Order within a brand: longer/more-specific aliases first so partial matches lose.
BRAND_ALIASES: dict[str, list[str]] = {
    "Rolex": ["Rolex"],
    "Omega": ["Ω Omega", "Omega"],
    "Vacheron Constantin": ["Vacheron Constantin", "Vacheron", "VC"],
    "Patek Philippe": ["Patek Philippe", "Patek", "PP"],
    "Piaget": ["Piaget"],
    "Bovet": ["Bovet 1822", "Bovet Fleurier", "Bovet"],
    "Parmigiani Fleurier": ["Parmigiani Fleurier", "Parmiggiani", "Parmigiani"],
    "Breitling": ["Breitling"],
    "Tudor": ["Rolex Tudor", "Tudor"],
    "A. Lange & Söhne": [
        "A. Lange & Söhne",
        "A. Lange & Sohne",
        "Lange & Söhne",
        "Lange and Sohne",
        "Lange",
    ],
    "Blancpain": ["Blancpain"],
    "Breguet": ["Breguet"],
    "Cartier": ["Cartier"],
}


def _casefold_strip_diacritics(text: str) -> str:
    """Lowercase + strip diacritics for case-insensitive alias matching."""
    nfkd = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in nfkd if not unicodedata.combining(c))
    return stripped.casefold()


def _build_brand_patterns() -> list[tuple[str, re.Pattern[str]]]:
    """Compile (canonical, pattern) pairs. Longer aliases first across all brands."""
    all_aliases: list[tuple[str, str]] = []
    for canonical, aliases in BRAND_ALIASES.items():
        for alias in aliases:
            all_aliases.append((canonical, alias))
    all_aliases.sort(key=lambda pair: len(pair[1]), reverse=True)

    patterns: list[tuple[str, re.Pattern[str]]] = []
    for canonical, alias in all_aliases:
        folded = _casefold_strip_diacritics(alias)
        escaped = re.escape(folded)
        escaped = escaped.replace(r"\ ", r"\s+")
        pattern = re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE)
        patterns.append((canonical, pattern))
    return patterns


_BRAND_PATTERNS = _build_brand_patterns()


def detect_brand(*texts: str | None) -> str | None:
    """Return canonical brand name if any alias matches any of the inputs, else None."""
    haystack_parts = [_casefold_strip_diacritics(t) for t in texts if t]
    if not haystack_parts:
        return None
    haystack = " \n ".join(haystack_parts)
    for canonical, pattern in _BRAND_PATTERNS:
        if pattern.search(haystack):
            return canonical
    return None


# Country names / codes. Canonical key = ISO 3166-1 alpha-2.
COUNTRY_ALIASES: dict[str, list[str]] = {
    "DE": ["DE", "DEU", "Germany", "Deutschland", "Германия"],
    "CH": ["CH", "CHE", "Switzerland", "Schweiz", "Suisse", "Svizzera", "Швейцария"],
    "FR": ["FR", "FRA", "France", "Francia", "Frankreich", "Франция"],
    "IT": ["IT", "ITA", "Italy", "Italia", "Italien", "Италия"],
    "ES": ["ES", "ESP", "Spain", "España", "Espana", "Spanien", "Испания"],
    "NL": ["NL", "NLD", "Netherlands", "Nederland", "Niederlande", "Нидерланды"],
    "BE": ["BE", "BEL", "Belgium", "Belgique", "België", "Belgien", "Бельгия"],
    "AT": ["AT", "AUT", "Austria", "Österreich", "Osterreich", "Австрия"],
    "PT": ["PT", "PRT", "Portugal", "Португалия"],
    "DK": ["DK", "DNK", "Denmark", "Danmark", "Дания"],
    "SE": ["SE", "SWE", "Sweden", "Sverige", "Швеция"],
    "NO": ["NO", "NOR", "Norway", "Norge", "Норвегия"],
    "FI": ["FI", "FIN", "Finland", "Suomi", "Финляндия"],
    "IE": ["IE", "IRL", "Ireland", "Ирландия"],
    "CZ": ["CZ", "CZE", "Czech Republic", "Czechia", "Česko", "Чехия"],
    "PL": ["PL", "POL", "Poland", "Polska", "Польша"],
    "HU": ["HU", "HUN", "Hungary", "Magyarország", "Венгрия"],
    "GR": ["GR", "GRC", "Greece", "Ελλάδα", "Греция"],
    "LU": ["LU", "LUX", "Luxembourg", "Люксембург"],
    "RO": ["RO", "ROU", "Romania", "România", "Румыния"],
    # Blacklisted, kept so we can detect and reject.
    "GB": [
        "GB",
        "GBR",
        "UK",
        "United Kingdom",
        "Great Britain",
        "England",
        "Scotland",
        "Wales",
        "Великобритания",
        "Англия",
    ],
    "US": ["US", "USA", "United States", "United States of America", "США"],
    "JP": ["JP", "JPN", "Japan", "Япония"],
    "TW": ["TW", "TWN", "Taiwan", "Тайвань"],
    "AE": ["AE", "ARE", "UAE", "United Arab Emirates", "ОАЭ"],
    "TR": ["TR", "TUR", "Turkey", "Türkiye", "Turkiye", "Турция"],
}


def _build_country_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for iso, aliases in COUNTRY_ALIASES.items():
        for alias in aliases:
            lookup[_casefold_strip_diacritics(alias)] = iso
    return lookup


_COUNTRY_LOOKUP = _build_country_lookup()


def normalize_country(value: str | None) -> str | None:
    """Return ISO 3166-1 alpha-2 code from any alias, or None."""
    if not value:
        return None
    key = _casefold_strip_diacritics(value.strip())
    return _COUNTRY_LOOKUP.get(key)


def country_from_city(city: str | None) -> str | None:
    """Look up an ISO-2 country code from a city name via config/city_to_country.yaml."""
    if not city:
        return None
    table = get_city_to_country()
    target = _casefold_strip_diacritics(city.strip())
    for name, iso in table.items():
        if _casefold_strip_diacritics(name) == target:
            return iso
    return None


def resolve_country(
    *,
    country: str | None = None,
    city: str | None = None,
) -> str | None:
    """Try direct country normalization first, then city-to-country fallback."""
    iso = normalize_country(country)
    if iso:
        return iso
    return country_from_city(city)


# ---------- Reference and year extraction ----------

# Reference patterns per brand. Conservative — misses rare formats rather than
# returning wrong values.
REFERENCE_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "Rolex": [
        re.compile(r"\b(?:ref(?:erence)?[.:]?\s*)?(\d{4,6}[A-Z]{0,3})\b"),
    ],
    "Patek Philippe": [
        re.compile(r"\b(\d{4}[A-Z]?)(?:/(\d{1,4}[A-Z]?(?:-\d{1,4})?))?\b"),
    ],
    "Omega": [
        re.compile(r"\b(\d{3}\.\d{2,3}\.\d{2,3}\.\d{2,3}\.\d{2,3}\.\d{2,3})\b"),
        re.compile(r"\b(\d{3,4}\.\d{2,4})\b"),
    ],
}

YEAR_PATTERN = re.compile(r"\b(19[5-9]\d|20[0-3]\d)\b")


def extract_reference(brand: str | None, text: str | None) -> str | None:
    """Best-effort reference extraction. Returns None if uncertain."""
    if not brand or not text:
        return None
    patterns = REFERENCE_PATTERNS.get(brand)
    if not patterns:
        return None
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            parts = [g for g in match.groups() if g]
            return "/".join(parts) if len(parts) > 1 else match.group(1)
    return None


def extract_year(text: str | None) -> int | None:
    """Extract a plausible production year (1950–2039) from text."""
    if not text:
        return None
    match = YEAR_PATTERN.search(text)
    return int(match.group(1)) if match else None


# ---------- Raw-to-Lot conversion ----------


@dataclass
class RawLot:
    """Minimal shape a source scraper must produce. Normalized later."""

    source: str
    source_lot_id: str
    url: str
    title: str
    raw_json: str

    description: str | None = None
    model: str | None = None
    reference: str | None = None
    year: int | None = None
    seller_country_raw: str | None = None
    seller_city: str | None = None
    estimate_low: float | None = None
    estimate_high: float | None = None
    current_bid: float | None = None
    currency: str | None = None
    images: list[str] = field(default_factory=list)
    auction_end_at: str | None = None  # ISO-8601 string; parsed upstream
