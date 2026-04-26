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
        rows = s.execute(
            select(Lot).where(Lot.source == "catawiki", Lot.source_lot_id == "abc-123")
        ).scalars().all()
        assert len(rows) == 1


def test_mark_rejected_updates_last_checked(tmp_db: None) -> None:
    _mark_rejected(_raw())
    with session_scope() as s:
        first = s.execute(
            select(Lot).where(Lot.source_lot_id == "abc-123")
        ).scalar_one()
        first_checked = first.last_checked_at

    _mark_rejected(_raw())
    with session_scope() as s:
        second = s.execute(
            select(Lot).where(Lot.source_lot_id == "abc-123")
        ).scalar_one()
        assert second.last_checked_at >= first_checked


def test_mark_rejected_then_accepted_does_not_overwrite_ghost(tmp_db: None) -> None:
    """If a rejected lot later becomes acceptable, _upsert currently treats
    the existing ghost row as already-present and only bumps timestamps.
    Documents the current behavior so we notice if it changes."""
    _mark_rejected(_raw())
    new_id = _upsert(_raw(), brand="Rolex", country="CH")
    assert new_id is None  # existing row suppresses re-creation
    with session_scope() as s:
        row = s.execute(select(Lot).where(Lot.source_lot_id == "abc-123")).scalar_one()
        assert row.ignored is True  # still a ghost
        assert row.brand is None
