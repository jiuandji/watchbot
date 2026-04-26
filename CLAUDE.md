# CLAUDE.md

Персональный Telegram-бот, который мониторит аукционы часов (Catawiki, WatchCollecting, Escrapalia, eBay) по whitelist брендов / blacklist стран продавца и присылает владельцу уведомления о новых лотах.

Бот **single-owner** — авторизация по `TELEGRAM_OWNER_ID`, никаких многопользовательских сценариев.

## Документация продукта

Код — это `watchbot/`. Полный контекст продукта — в соседних папках:

- `../иследование/` — рынок, источники, цены
- `../идея/` — концепция и ценность
- `../ТЗ/` — формальные требования (FR-/NFR- номера)
- `../дизайн/` — макеты сообщений (`03_message_design.md` — источник правды для шаблонов)
- `../задачник/00_backlog.md` — стабильные ID задач (T-100…T-405). Закрывая задачу, отмечай чекбокс там.

## Команды разработки

```bash
# Setup (uv обязателен)
uv sync --all-extras
cp .env.example .env  # заполнить TELEGRAM_BOT_TOKEN, TELEGRAM_OWNER_ID
uv run alembic upgrade head

# Запуск
uv run watchbot
# или
uv run python -m src.main

# Quality gates
uv run ruff check .
uv run ruff format .
uv run mypy .         # strict mode
uv run pytest
uv run pytest --cov=src
uv run pytest tests/unit/test_filter_engine.py::test_should_notify  # один тест
```

Python пинится на 3.12+. mypy в **strict** режиме — `disallow_untyped_defs = true`, без исключений.

## Архитектура

### Pipeline (стабилен на весь проект)

```
APScheduler tick (каждые N минут)
  → src/sources/<source>.py (SourceScraper)            # discover() yields RawLot
  → src/normalize.py                                    # бренд (FR-05), страна (FR-06), reference, год
  → src/filter_engine.py::evaluate                      # FR-07: whitelist бренд × blacklist страна
  → src/pipeline.py::_upsert                            # SQLAlchemy, idempotency по (source, source_lot_id)
  → src/notifier.py                                     # python-telegram-bot, троттлинг + retry
  → src/scheduler.py                                    # ставит Reminder за N часов до окончания аукциона
```

Источники "тупые" — отдают только `RawLot`, никакой бизнес-логики.

### Стек

| Слой | Решение |
|---|---|
| TG SDK | **`python-telegram-bot` 21.x** — НЕ aiogram. Вся работа через `Application` + `ApplicationBuilder` |
| ORM | SQLAlchemy 2.0 + Alembic |
| БД | SQLite (`data/bot.sqlite`) — одиночный пользователь, не нужен Postgres |
| Расписание | APScheduler (асинхронный scheduler внутри одного процесса с polling) |
| HTTP | `httpx` + `curl-cffi` (антибот, JA3 fingerprinting под скрапинг) |
| HTML-парсинг | `selectolax` |
| Конфиг | `pydantic-settings` + YAML (`config/*.yaml`). Приоритет: ENV > YAML > defaults |
| Логи | `structlog` (JSON в `logs/`) |
| Бэкапы | Ежесуточный дамп SQLite в `backups/` (T-405) |

### Инварианты данных (`src/models.py`)

- **Лот идемпотентен по `(source, source_lot_id)`.** Повторный скрапинг того же лота — UPDATE `last_checked_at` / `current_bid`, НЕ INSERT.
- **Отклонённые фильтром лоты записываются как ghost-rows** (`ignored=True, notified=True`). Без этого скрапер на каждом проходе тянул бы их детали заново — пустая трата запросов. См. `pipeline._mark_rejected`.
- **`Notification` пишется и при успехе, и при ошибке** (`status="ok"|"failed"`, плюс `error`) — чтобы был аудит, а не только зелёный путь.
- **`SourceHealth`** считает consecutive_failures на источник. Используется silence-watchdog'ом (`scheduler.py`), который алертит, если источник давно молчит.

### Конвенции бота

- **Команды живут в `src/commands.py`** (один модуль, `register_handlers(app)`). Это не aiogram — никаких Router'ов, регистрация через `app.add_handler(CommandHandler(...))`.
- **Шаблоны сообщений в `src/templates.py`** — pure функции, отдают HTML. Источник правды для дизайна — `../дизайн/03_message_design.md`. Не хардкодить тексты в `commands.py`/`notifier.py`.
- **Парсинг владельца:** все хендлеры должны проверять `update.effective_user.id == settings.telegram_owner_id` (или через middleware-фильтр). Чужие апдейты молча игнорируются.
- **Команды лотов:** `/lot_<id>` (динамический паттерн), `/last`, `/unignore`, `/pause`, `/resume`, `/status`. ID лотов — внутренние SQLAlchemy PK, не source_lot_id.

### Скрапинг

- **`curl-cffi` обязателен** для Catawiki / Cloudflare-защищённых источников — обычный httpx палится JA3-fingerprint'ом.
- **Каждый source — собственный класс** наследник `SourceScraper` (`src/sources/base.py`). `discover()` — async generator, отдаёт `RawLot`.
- **Импорт через try/except в `main._build_scrapers`** — если scraper не готов (T-200..T-350 в работе), бот стартует без него с warning-логом, а не падает.

### Конфиги

Три YAML в `config/`:
- `config.yaml` — интервалы polling, напоминания, алерты
- `filters.yaml` — whitelist брендов, blacklist стран
- `city_to_country.yaml` — маппинг city → country (когда источник не отдал страну явно)

Reload по `SIGHUP` (см. `main._reload`) — не нужно рестартовать бота, чтобы добавить бренд.

## Безопасность и секреты

- `TELEGRAM_BOT_TOKEN` — `SecretStr` (pydantic). Никогда не логировать.
- `.env` — в `.gitignore`. `.env.example` — в репо.
- `detect-secrets` подключён в `pre-commit` — нельзя случайно закоммитить ключ.
- Скрапер бьёт с задержками (см. `config.yaml`), не злоупотреблять — Catawiki/eBay банят по IP.

## Что НЕ ломать

- **mypy strict** — не добавлять `# type: ignore` без явного `[reason]`. Исключения только для `apscheduler.*` / `selectolax.*` (см. `pyproject.toml`).
- **Идемпотентность лотов** — ghost-row pattern в `_mark_rejected`. Удаление этой записи приведёт к потоку повторных уведомлений и бану от источников.
- **Single-owner модель** — не вводить multi-tenant таблицы `users`. Если когда-то понадобится — это отдельная миграция и отдельный задачник.

## Work tracking

ID задач в `../задачник/00_backlog.md` стабильны (`T-NNN`). Не переименовывать, не перенумеровывать. Закрывая — тикать чекбокс. Технические решения — в журнале решений (если нет — заведи `../задачник/journal.md`).

## Out of scope (MVP)

Согласно `../ТЗ/`: автоматический бид, OAuth-логин в источники, мульти-пользовательский режим, веб-интерфейс, синхронизация коллекции — всё P2/P3. MVP ограничен: discovery + notification + reminder.
