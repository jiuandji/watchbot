"""Entry point: starts Telegram polling, scheduler, signal handlers."""

from __future__ import annotations

import asyncio
import signal
from typing import Any

import structlog
from telegram.ext import Application, ApplicationBuilder

from .commands import register_handlers
from .config import get_settings, reload_configs
from .db import init_db
from .logging_setup import configure_logging
from .notifier import Notifier
from .scheduler import build_scheduler, shutdown

log = structlog.get_logger(__name__)


def _build_scrapers() -> dict[str, object]:
    """Factory map. Real scrapers are added as they come online (T-100+)."""
    scrapers: dict[str, object] = {}
    try:
        from .sources.catawiki import CatawikiScraper

        scrapers["catawiki"] = CatawikiScraper
    except ImportError:
        log.warning("scrapers.catawiki_unavailable")
    try:
        from .sources.watchcollecting import WatchCollectingScraper

        scrapers["watchcollecting"] = WatchCollectingScraper
    except ImportError:
        log.warning("scrapers.watchcollecting_unavailable")
    try:
        from .sources.escrapalia import EscrapaliaScraper

        scrapers["escrapalia"] = EscrapaliaScraper
    except ImportError:
        log.warning("scrapers.escrapalia_unavailable")
    return scrapers


async def _run() -> None:
    configure_logging()
    init_db()
    settings = get_settings()

    app: Application[Any, Any, Any, Any, Any, Any] = (
        ApplicationBuilder().token(settings.telegram_bot_token).build()
    )
    register_handlers(app)

    notifier = Notifier(app)
    scheduler = build_scheduler(notifier, _build_scrapers())

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _request_stop() -> None:
        log.info("main.stop_requested")
        stop_event.set()

    def _reload() -> None:
        log.info("main.sighup_reload")
        reload_configs()

    loop.add_signal_handler(signal.SIGTERM, _request_stop)
    loop.add_signal_handler(signal.SIGINT, _request_stop)
    try:
        loop.add_signal_handler(signal.SIGHUP, _reload)
    except (AttributeError, NotImplementedError):
        log.info("main.sighup_unsupported")

    await app.initialize()
    await app.start()
    assert app.updater is not None  # ApplicationBuilder always attaches one
    await app.updater.start_polling(drop_pending_updates=False)
    scheduler.start()
    log.info("main.started", owner_id=settings.telegram_owner_id)

    try:
        await stop_event.wait()
    finally:
        log.info("main.shutting_down")
        await shutdown(scheduler)
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
        log.info("main.stopped")


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
