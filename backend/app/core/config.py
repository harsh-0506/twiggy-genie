from pathlib import Path

from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    groq_api_key: SecretStr | None = Field(default=None, repr=False)
    groq_model: str = "openai/gpt-oss-120b"
    port: int = Field(default=8000, ge=1, le=65535)
    database_url: SecretStr | None = Field(default=None, repr=False)
    postgres_user: str | None = None
    postgres_password: SecretStr | None = None
    postgres_db: str | None = None
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    token_ttl_minutes: int = Field(default=1440, ge=1, le=525600)
    eval_requests_per_minute: int = Field(default=120, ge=1)
    order_step_seconds: int = Field(default=30, ge=1, le=86400)
    order_poll_seconds: int = Field(default=1, ge=1, le=3600)
    render_external_hostname: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9.-]+$"
    )
    mcp_allowed_hosts: list[str] = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    mcp_allowed_origins: list[str] = [
        "http://localhost:6274",
        "http://127.0.0.1:6274",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]

    @model_validator(mode="after")
    def validate_settings(self) -> Settings:
        self.connection_url()
        if self.render_external_hostname:
            self.mcp_allowed_hosts = [*self.mcp_allowed_hosts, f"127.0.0.1:{self.port}"]
        if (
            self.render_external_hostname
            and self.render_external_hostname not in self.mcp_allowed_hosts
        ):
            self.mcp_allowed_hosts = [
                *self.mcp_allowed_hosts,
                self.render_external_hostname,
            ]
        return self

    def connection_url(self) -> URL:
        driver = "postgresql+psycopg"
        if self.database_url is not None:
            raw = self.database_url.get_secret_value()
            try:
                if not raw.startswith("postgresql://"):
                    raise ValueError
                params = conninfo_to_dict(raw)
                host = params.pop("host")
                port = int(params.pop("port", 5432))
                if (
                    not 1 <= port <= 65535
                    or not host
                    or "," in host
                    or "service" in params
                    or "hostaddr" in params
                ):
                    raise ValueError
                return URL.create(
                    driver,
                    username=params.pop("user"),
                    password=params.pop("password"),
                    host=host,
                    port=port,
                    database=params.pop("dbname"),
                    query=params,
                )
            except ProgrammingError, KeyError, ValueError:
                raise ValueError(
                    "Invalid DATABASE_URL. Supply a complete PostgreSQL URI."
                ) from None
        if not (
            self.postgres_user
            and self.postgres_password
            and self.postgres_db
            and self.postgres_host
        ):
            raise ValueError(
                "Local mode requires POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB and a host"
            )
        return URL.create(
            driver,
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )
