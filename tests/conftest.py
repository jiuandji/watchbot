"""Shared pytest fixtures."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test:token")
os.environ.setdefault("TELEGRAM_OWNER_IDS", "[1]")
# Isolate test DB from the real one.
TEST_DB_PATH = Path(__file__).parent / "_test.sqlite"
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB_PATH.resolve()}"


@pytest.fixture(autouse=True)
def _clear_config_caches() -> Iterator[None]:
    from src.config import reload_configs

    reload_configs()
    yield
    reload_configs()


@pytest.fixture()
def tmp_db() -> Iterator[None]:
    from src import db
    from src.models import Base

    db.get_engine.cache_clear()
    db.get_session_factory.cache_clear()
    engine = db.get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)
    db.get_engine.cache_clear()
    db.get_session_factory.cache_clear()
    if TEST_DB_PATH.exists():
        TEST_DB_PATH.unlink()
