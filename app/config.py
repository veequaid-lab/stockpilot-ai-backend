"""Central configuration. Everything is environment-driven; no secrets ship in the APK."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = BASE_DIR / ".cache"
CACHE_DIR.mkdir(exist_ok=True)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"), env_prefix="STOCKPILOT_", extra="ignore"
    )

    app_name: str = "StockPilot AI"
    environment: str = "paper"
    # SQLite is the zero-config local default. Point this at Postgres (Supabase)
    # for production: postgresql+psycopg://user:pass@host:5432/postgres
    database_url: str = f"sqlite:///{BASE_DIR / 'stockpilot.db'}"
    admin_api_key: str = "change-me-admin-key"
    cors_origins: str = "*"

    # SEC requires a declared User-Agent with contact details.
    sec_user_agent: str = "StockPilot AI research (set STOCKPILOT_SEC_USER_AGENT to your email)"

    # Scheduling
    scheduler_enabled: bool = True
    research_mode: str = "three_cycle"  # three_cycle | weekly | manual
    research_hour: int = 6
    research_minute: int = 30
    timezone: str = "UTC"
    weekly_day: str = "mon"
    max_candidates_per_run: int = 30
    max_universe_scan: int = 4000
    min_avg_dollar_volume: float = 2_000_000.0
    min_price: float = 3.0
    min_bars: int = 120
    paper_mode: bool = True

    # Optional provider keys (implemented adapters; absent keys degrade honestly)
    fmp_api_key: str = ""
    twelve_data_api_key: str = ""
    alpha_vantage_api_key: str = ""
    massive_api_key: str = ""
    news_api_key: str = ""
    reddit_client_id: str = ""
    reddit_client_secret: str = ""
    x_bearer_token: str = ""
    discord_bot_token: str = ""
    slack_bot_token: str = ""

    # Firebase Cloud Messaging (HTTP v1 service account JSON path)
    fcm_credentials_path: str = ""
    fcm_project_id: str = ""

    rate_limit_per_minute: int = 120


@lru_cache
def get_settings() -> Settings:
    return Settings()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)
