"""Lot filtering (ТЗ FR-07). Decides whether a raw lot merits a notification."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import FiltersConfig, get_filters_config
from .normalize import RawLot, detect_brand, resolve_country


@dataclass(frozen=True)
class FilterDecision:
    """Outcome of filtering a raw lot. Always carries a reason for the audit log."""

    accepted: bool
    brand: str | None
    country: str | None
    reason: str

    def __bool__(self) -> bool:
        return self.accepted


def _contains_fake_keyword(text: str, keywords: list[str]) -> str | None:
    """Return the matched keyword (lowercased) or None."""
    folded = text.casefold()
    for kw in keywords:
        pattern = re.compile(rf"(?<!\w){re.escape(kw.casefold())}(?!\w)")
        if pattern.search(folded):
            return kw.casefold()
    return None


def _ebay_seller_ok(lot: RawLot, cfg: FiltersConfig) -> tuple[bool, str]:
    """Apply eBay-specific seller reputation gate (ТЗ FR-07, eBay section)."""
    raw = lot.raw_json or ""
    # Seller metadata lives in raw_json because scrapers differ; cheap substring check.
    score_match = re.search(r'"feedback_score"\s*:\s*(\d+)', raw)
    percent_match = re.search(r'"feedback_percent"\s*:\s*([\d.]+)', raw)
    if not score_match or not percent_match:
        return False, "ebay: seller reputation not found in raw_json"
    score = int(score_match.group(1))
    percent = float(percent_match.group(1))
    if score < cfg.ebay_seller.min_feedback_score:
        return False, f"ebay: feedback_score={score} < {cfg.ebay_seller.min_feedback_score}"
    if percent < cfg.ebay_seller.min_feedback_percent:
        return False, f"ebay: feedback_percent={percent} < {cfg.ebay_seller.min_feedback_percent}"
    return True, "ebay: seller reputation ok"


def evaluate(lot: RawLot, cfg: FiltersConfig | None = None) -> FilterDecision:
    """Pure function: should this RawLot trigger a notification?

    Checks in order: brand whitelist, country blacklist, eBay anti-fake, eBay seller rep.
    Does not touch the DB — deduplication (already-seen / ignored) happens in the pipeline.
    """
    cfg = cfg or get_filters_config()

    brand = detect_brand(lot.title, lot.description, lot.model)
    if brand is None:
        return FilterDecision(False, None, None, "brand not detected")
    if brand not in cfg.whitelist_brands:
        return FilterDecision(False, brand, None, f"brand '{brand}' not in whitelist")

    country = resolve_country(country=lot.seller_country_raw, city=lot.seller_city)
    if country is None:
        return FilterDecision(False, brand, None, "seller country could not be resolved")
    if country in cfg.blacklist_countries:
        return FilterDecision(False, brand, country, f"country '{country}' is blacklisted")

    if lot.source == "ebay":
        blob = " ".join(filter(None, [lot.title, lot.description]))
        hit = _contains_fake_keyword(blob, cfg.ebay_anti_fake_keywords)
        if hit:
            return FilterDecision(False, brand, country, f"ebay: anti-fake keyword '{hit}'")
        ok, reason = _ebay_seller_ok(lot, cfg)
        if not ok:
            return FilterDecision(False, brand, country, reason)

    return FilterDecision(True, brand, country, "accepted")


def should_notify(lot: RawLot, cfg: FiltersConfig | None = None) -> bool:
    """Boolean shortcut for the common case."""
    return evaluate(lot, cfg).accepted
