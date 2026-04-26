"""Configuration loader. Priority: env > YAML > defaults."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"


class SourceConfig(BaseModel):
    enabled: bool = True
    poll_interval_minutes: int


class SourcesConfig(BaseModel):
    catawiki: SourceConfig
    escrapalia: SourceConfig
    watchcollecting: SourceConfig
    ebay: SourceConfig


class NotificationsConfig(BaseModel):
    max_description_chars: int = 250
    throttle_per_second: int = 1
    display_timezone: str = "Europe/Moscow"


class RemindersConfig(BaseModel):
    enabled: bool = True
    offsets_hours: list[int] = Field(default_factory=lambda: [24, 2])


class AlertsConfig(BaseModel):
    source_silence_hours: int = 6
    daily_error_rate_threshold: float = 0.5


class BackupConfig(BaseModel):
    enabled: bool = True
    schedule_hour_msk: int = 3
    keep_days: int = 30


class RetryConfig(BaseModel):
    max_attempts: int = 3
    backoff_seconds: list[int] = Field(default_factory=lambda: [30, 120, 600])


class ScrapingConfig(BaseModel):
    user_agents: list[str]
    request_delay_seconds: list[float] = Field(default_factory=lambda: [2.0, 5.0])
    retry: RetryConfig


class EbaySellerConfig(BaseModel):
    min_feedback_score: int = 100
    min_feedback_percent: float = 98.0


class FiltersConfig(BaseModel):
    whitelist_brands: list[str]
    blacklist_countries: list[str]
    ebay_seller: EbaySellerConfig
    ebay_anti_fake_keywords: list[str]


class RuntimeConfig(BaseModel):
    sources: SourcesConfig
    notifications: NotificationsConfig
    reminders: RemindersConfig
    alerts: AlertsConfig
    backup: BackupConfig
    scraping: ScrapingConfig


class Settings(BaseSettings):
    """Secrets and per-environment overrides loaded from .env / environment."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    telegram_bot_token: str
    telegram_owner_ids: list[int] = Field(default_factory=list)

    @field_validator("telegram_owner_ids", mode="before")
    @classmethod
    def _parse_owner_ids(cls, v: Any) -> list[int]:
        if v is None or v == "":
            return []
        if isinstance(v, list):
            return [int(x) for x in v]
        if isinstance(v, int):
            return [v]
        return [int(x.strip()) for x in str(v).split(",") if x.strip()]

    @property
    def telegram_owner_id(self) -> int:
        """Primary owner — first entry. For legacy call sites that expect a single id."""
        if not self.telegram_owner_ids:
            raise ValueError("telegram_owner_ids is empty")
        return self.telegram_owner_ids[0]

    ebay_app_id: str = ""
    ebay_cert_id: str = ""
    ebay_dev_id: str = ""
    ebay_environment: str = "production"

    log_level: str = "INFO"
    database_url: str = "sqlite:///data/bot.sqlite"
    timezone: str = "Europe/Moscow"


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {path}, got {type(data).__name__}")
    return data


@lru_cache(maxsize=1)
def get_runtime_config() -> RuntimeConfig:
    return RuntimeConfig(**_load_yaml(CONFIG_DIR / "config.yaml"))


@lru_cache(maxsize=1)
def get_filters_config() -> FiltersConfig:
    return FiltersConfig(**_load_yaml(CONFIG_DIR / "filters.yaml"))


@lru_cache(maxsize=1)
def get_city_to_country() -> dict[str, str]:
    data = _load_yaml(CONFIG_DIR / "city_to_country.yaml")
    return {str(k): str(v).upper() for k, v in data.items()}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


def reload_configs() -> None:
    """Drop YAML + .env caches. Called by SIGHUP handler (T-409)."""
    get_runtime_config.cache_clear()
    get_filters_config.cache_clear()
    get_city_to_country.cache_clear()
    get_settings.cache_clear()
