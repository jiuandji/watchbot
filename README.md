# watchbot

Персональный Telegram-бот для мониторинга часовых аукционов (Catawiki, WatchCollecting, eBay, Escrapalia) по заданному whitelist брендов и blacklist стран продавца.

## Требования
- Python 3.12+
- `uv` (рекомендуется) или `pip`
- Аккаунт BotFather (токен) и Telegram user ID владельца

## Установка
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # если uv не установлен
uv sync --all-extras
cp .env.example .env                              # заполнить TELEGRAM_BOT_TOKEN / TELEGRAM_OWNER_ID
```

## Запуск
```bash
uv run watchbot
# или
uv run python -m src.main
```

## Структура
```
watchbot/
├── config/                # YAML конфигурация (читается с приоритетом ENV > YAML > defaults)
│   ├── config.yaml        # интервалы опроса, напоминания, алерты
│   ├── filters.yaml       # whitelist брендов, blacklist стран
│   └── city_to_country.yaml
├── data/                  # SQLite (bot.sqlite)
├── logs/                  # структурированные JSON-логи
├── backups/               # ежесуточные дампы SQLite (T-405)
├── migrations/            # Alembic
├── src/
│   ├── config.py          # Pydantic settings + YAML loader
│   ├── models.py          # SQLAlchemy ORM (lots, notifications, reminders, source_health, settings)
│   ├── db.py              # engine + session_scope
│   ├── normalize.py       # FR-05 бренды, FR-06 страны, reference/year extractors
│   ├── filter_engine.py   # FR-07 should_notify
│   ├── templates.py       # HTML-шаблоны сообщений (дизайн §3)
│   ├── notifier.py        # Telegram-обёртка, троттлинг, retry
│   ├── pipeline.py        # ingest: scraper → normalize → filter → persist → notify
│   ├── commands.py        # /start /help /status /pause /resume /last /unignore /lot_<id>
│   ├── scheduler.py       # APScheduler (polling, reminders, silence watchdog)
│   ├── logging_setup.py   # structlog конфиг
│   ├── main.py            # entry point + signal handlers
│   └── sources/
│       ├── base.py        # абстрактный SourceScraper
│       └── catawiki.py    # (в разработке — T-200)
└── tests/                 # pytest
```

## Тесты
```bash
uv run pytest
uv run pytest --cov=src
```

## Статус
Stage 0 + ядро Stage 1 сделаны (см. `задачник/00_backlog.md`). Скраперы источников (Catawiki/WatchCollecting/Escrapalia/eBay) — в разработке (T-200…T-350). Перед запуском нужны boss-токены в `.env` и первая миграция Alembic.

## Связанные документы
- ТЗ: `../ТЗ/`
- Дизайн сообщений: `../дизайн/03_message_design.md`
- Задачник: `../задачник/`
