from __future__ import annotations

from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    telegram_bot_token: str = ""
    admin_user_id: int = 0
    allowed_chat_ids: list[int] = []

    fake_llm: bool = True
    llm_model: str = "openai/gpt-4o-mini"
    llm_api_key: str = ""
    llm_timeout_seconds: float = 20.0
    llm_max_retries: int = 2

    database_url: str = "sqlite:///./data/pmbot.db"

    timezone: str = "UTC"
    checkin_time: str = "09:00"
    midday_pass_time: str = "13:00"
    digest_time: str = "17:30"
    weekly_summary_day: str = "mon"
    weekly_summary_time: str = "09:30"
    scheduler_tick_seconds: int = 300

    confidence_threshold: float = 0.75
    daily_proactive_cap: int = 3
    recent_update_hours: int = 6
    quiet_hours_start: str = "21:00"
    quiet_hours_end: str = "08:00"
    grace_window_hours: int = 4
    review_reminder_hours: int = 24
    clarification_expiry_hours: int = 24

    @field_validator("allowed_chat_ids", mode="before")
    @classmethod
    def _parse_chat_ids(cls, v: object) -> list[int]:
        if isinstance(v, list):
            return [int(x) for x in v]
        if isinstance(v, int):
            return [v]
        if isinstance(v, str):
            raw = v.strip()
            if not raw:
                return []
            return [int(part.strip()) for part in raw.split(",") if part.strip()]
        return []

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
