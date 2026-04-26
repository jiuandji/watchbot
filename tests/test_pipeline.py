"""Pipeline-level tests: rejection ghost-rows, upsert idempotency."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from src.db import session_scope
from src.models import Lot
from src.normalize import RawLot
from src.pipeline import _mark_rejected, _upsert


def _raw(**overrides: Any) -> RawLot:
    base: dict[str, Any] = {
        "source": "catawiki",
        "source_lot_id": "abc-123",
        "url": "https://www.catawiki.com/en/l/abc-123-some-slug",
        "title": "Some Watch Lot",
        "raw_json": "{}",
    }
    base.update(overrides)
    return RawLot(**base)


def test_mark_rejected_inserts_ghost_row(tmp_db: None) -> None:
    _mark_rejected(_raw())
    with session_scope() as s:
        row = s.execute(
            select(Lot).where(Lot.source == "catawiki", Lot.source_lot_id == "abc-123")
        ).scalar_one()
        assert row.ignored is True
        assert row.notified is True
        assert row.brand is None
        assert row.seller_country is None
        assert row.title == "Some Watch Lot"


def test_mark_rejected_is_idempotent(tmp_db: None) -> None:
    _mark_rejected(_raw())
    _mark_rejected(_raw())  # second call must not duplicate
    with session_scope() as s:
        rows = (
            s.execute(select(Lot).where(Lot.source == "catawiki", Lot.source_lot_id == "abc-123"))
            .scalars()
            .all()
        )
        assert len(rows) == 1


def test_mark_rejected_updates_last_checked(tmp_db: None) -> None:
    _mark_rejected(_raw())
    with session_scope() as s:
        first = s.execute(select(Lot).where(Lot.source_lot_id == "abc-123")).scalar_one()
        first_checked = first.last_checked_at

    _mark_rejected(_raw())
    with session_scope() as s:
        second = s.execute(select(Lot).where(Lot.source_lot_id == "abc-123")).scalar_one()
        assert second.last_checked_at >= first_checked


def test_mark_rejected_then_accepted_does_not_overwrite_ghost(tmp_db: None) -> None:
    """If a rejected lot later becomes acceptable, _upsert currently treats
    the existing ghost row as already-present and only bumps timestamps.
    Documents the current behavior so we notice if it changes."""
    _mark_rejected(_raw())
    result = _upsert(_raw(), brand="Rolex", country="CH")
    assert result.lot_id is None  # existing row suppresses re-creation
    assert result.duplicate_of is None
    with session_scope() as s:
        row = s.execute(select(Lot).where(Lot.source_lot_id == "abc-123")).scalar_one()
        assert row.ignored is True  # still a ghost
        assert row.brand is None


def test_cross_source_duplicate_is_detected_and_suppressed(tmp_db: None) -> None:
    """T-203: a second lot with same (brand, reference, year) from a different
    source is linked to the first and should NOT trigger a notification."""
    first = _upsert(
        _raw(
            source="catawiki",
            source_lot_id="cw-1",
            title="Rolex Submariner 16610 from 2003",
            description="Original dial, ref 16610, year 2003",
        ),
        brand="Rolex",
        country="CH",
    )
    assert first.lot_id is not None
    assert first.duplicate_of is None

    second = _upsert(
        _raw(
            source="watchcollecting",
            source_lot_id="wc-9",
            url="https://watchcollecting.com/items/wc-9",
            title="Rolex Submariner 16610",
            description="Ref. 16610, 2003 production.",
        ),
        brand="Rolex",
        country="DE",
    )
    assert second.lot_id is None  # suppressed
    assert second.duplicate_of == first.lot_id

    with session_scope() as s:
        canonical = s.get(Lot, first.lot_id)
        assert canonical is not None and canonical.duplicate_of_lot_id is None
        dup = s.execute(select(Lot).where(Lot.source_lot_id == "wc-9")).scalar_one()
        assert dup.duplicate_of_lot_id == first.lot_id
        assert dup.notified is True  # suppression flag


def test_cross_source_duplicate_requires_year(tmp_db: None) -> None:
    """Without a year we don't have enough confidence — never link."""
    first = _upsert(
        _raw(
            source="catawiki",
            source_lot_id="cw-2",
            title="Rolex Submariner 16610",
            description="Ref 16610, no year stated",
        ),
        brand="Rolex",
        country="CH",
    )
    assert first.lot_id is not None
    second = _upsert(
        _raw(
            source="watchcollecting",
            source_lot_id="wc-2",
            url="https://watchcollecting.com/items/wc-2",
            title="Rolex Submariner 16610",
            description="Ref. 16610",
        ),
        brand="Rolex",
        country="DE",
    )
    assert second.lot_id is not None  # treated as a separate lot
    assert second.duplicate_of is None


def test_cross_source_duplicate_does_not_link_within_same_source(tmp_db: None) -> None:
    """Same brand+ref+year from the SAME source must stay independent —
    intra-source duplicates are someone else's problem."""
    first = _upsert(
        _raw(
            source="catawiki",
            source_lot_id="cw-3a",
            title="Rolex Submariner 16610 2003",
            description="Ref 16610, 2003",
        ),
        brand="Rolex",
        country="CH",
    )
    second = _upsert(
        _raw(
            source="catawiki",
            source_lot_id="cw-3b",
            url="https://www.catawiki.com/en/l/cw-3b",
            title="Rolex Submariner 16610 2003 (different listing)",
            description="Ref 16610, 2003",
        ),
        brand="Rolex",
        country="CH",
    )
    assert first.lot_id is not None
    assert second.lot_id is not None
    assert second.duplicate_of is None
