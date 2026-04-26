"""Alembic env. Uses SQLAlchemy metadata from src.models for autogeneration.

URL precedence: env var DATABASE_URL > alembic.ini's sqlalchemy.url. The env
override is critical — without it `alembic upgrade/downgrade` always targets
the file pinned in alembic.ini regardless of any DATABASE_URL in the shell,
which on 2026-04-26 caused an accidental `downgrade base` on the production
DB. See ../задачник/journal.md for the post-mortem.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.models import Base  # noqa: E402

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _resolve_sqlite_path(url: str) -> str:
    """Mirror src.db._resolve_sqlite_path so relative sqlite paths anchor to
    PROJECT_ROOT (not the alembic CWD)."""
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return url
    raw = url[len(prefix) :]
    path = Path(raw)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return f"{prefix}{path}"


def _resolve_url() -> str:
    """Pick the DB URL: ENV first, then alembic.ini, then a hard error."""
    env_url = os.environ.get("DATABASE_URL")
    if env_url:
        return _resolve_sqlite_path(env_url)
    ini_url = config.get_main_option("sqlalchemy.url")
    if not ini_url:
        raise RuntimeError(
            "No DATABASE_URL in env and no sqlalchemy.url in alembic.ini — refusing to migrate."
        )
    return _resolve_sqlite_path(ini_url)


def run_migrations_offline() -> None:
    url = _resolve_url()
    print(f"[alembic] target URL: {url}", file=sys.stderr)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = dict(config.get_section(config.config_ini_section, {}) or {})
    section["sqlalchemy.url"] = _resolve_url()
    print(f"[alembic] target URL: {section['sqlalchemy.url']}", file=sys.stderr)
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
