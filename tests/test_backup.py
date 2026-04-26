"""Backup tests (T-406): create_backup, rotate_backups."""

from __future__ import annotations

import gzip
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src import backup as backup_mod


@pytest.fixture()
def tmp_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect PROJECT_ROOT (and thus backups/) to a tmp path, and pin the
    sqlite DB path under it. Returns the tmp root."""
    monkeypatch.setattr(backup_mod, "PROJECT_ROOT", tmp_path)
    db_path = tmp_path / "data" / "bot.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # Create a tiny SQLite DB so create_backup has something to copy.
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO t (val) VALUES ('hello'), ('world')")
    conn.commit()
    conn.close()

    fake_settings = type("S", (), {"database_url": f"sqlite:///{db_path}"})()
    monkeypatch.setattr(backup_mod, "get_settings", lambda: fake_settings)
    return tmp_path


def test_create_backup_writes_gzipped_snapshot(tmp_layout: Path) -> None:
    now = datetime(2026, 4, 27, 3, 0, 0, tzinfo=UTC)
    gz = backup_mod.create_backup(now=now)

    assert gz.exists()
    assert gz.name == "bot-2026-04-27.sqlite.gz"
    assert gz.parent == tmp_layout / "backups"
    # Ungzip and confirm the snapshot has our test data.
    with gzip.open(gz, "rb") as f:
        snapshot = tmp_layout / "_decompressed.sqlite"
        snapshot.write_bytes(f.read())
    conn = sqlite3.connect(str(snapshot))
    rows = list(conn.execute("SELECT val FROM t ORDER BY id"))
    conn.close()
    assert rows == [("hello",), ("world",)]


def test_create_backup_overwrites_same_day(tmp_layout: Path) -> None:
    now = datetime(2026, 4, 27, 3, 0, 0, tzinfo=UTC)
    first = backup_mod.create_backup(now=now)
    first_size = first.stat().st_size
    # Add more data and re-run on the same day — gz must reflect new state.
    db = tmp_layout / "data" / "bot.sqlite"
    conn = sqlite3.connect(str(db))
    for i in range(50):
        conn.execute("INSERT INTO t (val) VALUES (?)", (f"row-{i}",))
    conn.commit()
    conn.close()

    second = backup_mod.create_backup(now=now)
    assert second == first  # same path
    assert second.stat().st_size != first_size  # but different content


def test_create_backup_raises_if_db_missing(tmp_layout: Path) -> None:
    (tmp_layout / "data" / "bot.sqlite").unlink()
    with pytest.raises(FileNotFoundError):
        backup_mod.create_backup()


def test_rotate_backups_deletes_old_files(tmp_layout: Path) -> None:
    out = tmp_layout / "backups"
    out.mkdir(exist_ok=True)
    # Create fake gz files dated relative to "today".
    today = datetime(2026, 4, 27, tzinfo=UTC)
    days_ago = {0: "fresh", 5: "recent", 14: "edge", 15: "stale", 60: "ancient"}
    for delta, _label in days_ago.items():
        d = (today - timedelta(days=delta)).date()
        (out / f"bot-{d:%Y-%m-%d}.sqlite.gz").write_bytes(b"x")
    # And an unrelated file that must NOT be touched.
    (out / "manual-something.sqlite").write_bytes(b"y")

    deleted = backup_mod.rotate_backups(keep_days=14, now=today)
    assert deleted == 2  # 15-day and 60-day

    remaining = sorted(p.name for p in out.glob("*"))
    assert "manual-something.sqlite" in remaining
    assert "bot-2026-04-27.sqlite.gz" in remaining  # fresh
    assert "bot-2026-04-13.sqlite.gz" in remaining  # edge (exactly 14)
    assert not any("2026-04-12" in n for n in remaining)  # 15 days — deleted
    assert not any("2026-02-26" in n for n in remaining)  # 60 days — deleted


def test_rotate_backups_skips_files_with_unparseable_names(tmp_layout: Path) -> None:
    out = tmp_layout / "backups"
    out.mkdir(exist_ok=True)
    (out / "bot-not-a-date.sqlite.gz").write_bytes(b"x")
    (out / "bot-2020-01-01.sqlite.gz").write_bytes(b"x")  # very old

    today = datetime(2026, 4, 27, tzinfo=UTC)
    deleted = backup_mod.rotate_backups(keep_days=14, now=today)
    assert deleted == 1
    assert (out / "bot-not-a-date.sqlite.gz").exists()


def test_rotate_backups_handles_missing_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_mod, "PROJECT_ROOT", tmp_path)
    # No `backups/` subdir.
    assert backup_mod.rotate_backups(keep_days=14) == 0


def test_create_backup_rejects_non_sqlite_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_mod, "PROJECT_ROOT", tmp_path)
    fake_settings = type("S", (), {"database_url": "postgresql://x/y"})()
    monkeypatch.setattr(backup_mod, "get_settings", lambda: fake_settings)
    with pytest.raises(RuntimeError, match="sqlite"):
        backup_mod.create_backup()


# ---- scheduler integration ----


@pytest.mark.asyncio
async def test_run_daily_backup_creates_and_sends(
    tmp_layout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from src.scheduler import _run_daily_backup

    notifier = MagicMock()
    notifier.send_document = AsyncMock(
        return_value=type("R", (), {"ok": True, "error": None, "message_id": 1})()
    )
    notifier.send_plain = AsyncMock()

    await _run_daily_backup(notifier)

    notifier.send_document.assert_awaited_once()
    sent_path = notifier.send_document.await_args.args[0]
    assert isinstance(sent_path, Path)
    assert sent_path.name.startswith("bot-")
    assert sent_path.exists()
    notifier.send_plain.assert_not_awaited()


@pytest.mark.asyncio
async def test_run_daily_backup_alerts_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from src import scheduler as sched_mod
    from src.scheduler import _run_daily_backup

    def boom(**_kw: object) -> Path:
        raise RuntimeError("disk full")

    monkeypatch.setattr(sched_mod, "create_backup", boom)
    notifier = MagicMock()
    notifier.send_plain = AsyncMock()
    notifier.send_document = AsyncMock()

    await _run_daily_backup(notifier)

    notifier.send_plain.assert_awaited_once()
    text = notifier.send_plain.await_args.args[0]
    assert "Ежедневный бэкап" in text
    assert "disk full" in text
    notifier.send_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_run_daily_backup_skipped_when_disabled(
    tmp_layout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    # Patch the runtime config to return enabled=False.
    from src import scheduler as sched_mod
    from src.scheduler import _run_daily_backup

    class _Backup:
        enabled = False
        keep_days = 30
        schedule_hour_msk = 3

    class _Cfg:
        backup = _Backup()

    monkeypatch.setattr(sched_mod, "get_runtime_config", lambda: _Cfg())
    notifier = MagicMock()
    notifier.send_document = AsyncMock()
    notifier.send_plain = AsyncMock()

    await _run_daily_backup(notifier)

    notifier.send_document.assert_not_awaited()
    notifier.send_plain.assert_not_awaited()
