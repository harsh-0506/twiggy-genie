from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env", extra="ignore"
    )

    postgres_user: str
    postgres_password: SecretStr
    postgres_db: str
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    token_ttl_minutes: int = Field(default=1440, ge=1, le=525600)
    eval_requests_per_minute: int = Field(default=120, ge=1)
    order_step_seconds: int = Field(default=30, ge=1, le=86400)
    order_poll_seconds: int = Field(default=1, ge=1, le=3600)
