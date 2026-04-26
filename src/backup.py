"""Daily SQLite backup. T-406 / T-407.

Uses sqlite3.Connection.backup() — the SQLite online-backup API. Unlike a
plain file copy, it produces a transactionally consistent snapshot even
while the bot is actively writing through WAL.
"""

from __future__ import annotations

import gzip
import shutil
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import structlog

from .config import PROJECT_ROOT, get_settings

log = structlog.get_logger(__name__)

_BACKUP_PREFIX = "bot-"
_BACKUP_SUFFIX = ".sqlite.gz"


def _resolve_db_path() -> Path:
    """Decode sqlite:/// URL into a Path. Mirrors src.db._resolve_sqlite_path."""
    url = get_settings().database_url
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        raise RuntimeError(f"Backup only supports sqlite URLs, got: {url}")
    raw = url[len(prefix) :]
    path = Path(raw)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def backup_dir() -> Path:
    return PROJECT_ROOT / "backups"


def _filename_for(d: date) -> str:
    return f"{_BACKUP_PREFIX}{d:%Y-%m-%d}{_BACKUP_SUFFIX}"


def create_backup(*, now: datetime | None = None) -> Path:
    """Take a hot SQLite backup, gzip it, return the gzipped file path.

    Files are named `bot-YYYY-MM-DD.sqlite.gz` in `backups/`. If a backup
    for the same date already exists, it gets overwritten.
    """
    now = now or datetime.now(UTC)
    db_path = _resolve_db_path()
    if not db_path.exists():
        raise FileNotFoundError(f"DB file not found: {db_path}")

    out_dir = backup_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_path = out_dir / f"{_BACKUP_PREFIX}{now:%Y-%m-%d}.sqlite"
    gz_path = out_dir / _filename_for(now.date())

    src_conn = sqlite3.connect(str(db_path))
    dst_conn = sqlite3.connect(str(raw_path))
    try:
        with dst_conn:
            src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    with raw_path.open("rb") as src, gzip.open(gz_path, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst)
    raw_path.unlink()

    size = gz_path.stat().st_size
    log.info("backup.created", path=str(gz_path), size=size)
    return gz_path


def rotate_backups(*, keep_days: int, now: datetime | None = None) -> int:
    """Delete `bot-YYYY-MM-DD.sqlite.gz` files older than `keep_days` days.
    Returns the number of files deleted. Other files in `backups/` (e.g. the
    manual incident artefacts) are left untouched."""
    out_dir = backup_dir()
    if not out_dir.exists():
        return 0
    today = (now or datetime.now(UTC)).date()
    deleted = 0
    for p in sorted(out_dir.glob(f"{_BACKUP_PREFIX}*{_BACKUP_SUFFIX}")):
        stem = p.name[len(_BACKUP_PREFIX) : -len(_BACKUP_SUFFIX)]
        try:
            d = datetime.strptime(stem, "%Y-%m-%d").date()
        except ValueError:
            continue  # not our naming pattern
        age = (today - d).days
        if age > keep_days:
            p.unlink()
            deleted += 1
            log.info("backup.rotated", path=str(p), age_days=age)
    return deleted
