"""Environment-backed application settings."""

import secrets
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import EmailStr, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings loaded from environment variables and an optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    app_name: str = "ProjectFlow API"
    app_version: str = "0.1.0"
    environment: str = "development"
    database_url: str = (
        "postgresql+psycopg://projectflow:projectflow@localhost:5432/projectflow"
    )
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    jwt_secret: SecretStr | None = None
    jwt_issuer: str = "projectflow-api"
    jwt_audience: str = "projectflow-client"
    access_token_lifetime_minutes: int = 30
    refresh_token_lifetime_days: int = 7
    redis_url: str = Field(default="redis://127.0.0.1:6379/0", repr=False)
    cache_enabled: bool = True
    cache_ttl_seconds: int = Field(default=60, ge=1)
    websocket_enabled: bool = True
    websocket_auth_timeout_seconds: float = Field(default=5, gt=0, le=30)
    websocket_access_check_interval_seconds: float = Field(default=15, gt=0, le=60)
    rate_limit_enabled: bool = True
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    rate_limit_login_requests: int = Field(default=10, ge=1)
    rate_limit_register_requests: int = Field(default=5, ge=1)
    rate_limit_refresh_requests: int = Field(default=30, ge=1)
    celery_broker_url: str = Field(default="redis://127.0.0.1:6379/1", repr=False)
    refresh_token_cleanup_enabled: bool = True
    refresh_token_cleanup_interval_seconds: int = Field(default=3600, ge=1)
    refresh_token_retention_days: int = Field(default=7, ge=1)
    email_notifications_enabled: bool = False
    smtp_host: str = "127.0.0.1"
    smtp_port: int = Field(default=1025, ge=1, le=65535)
    smtp_username: str = Field(default="", repr=False)
    smtp_password: SecretStr = Field(default_factory=lambda: SecretStr(""))
    smtp_from_email: EmailStr = "projectflow@example.com"
    smtp_starttls: bool = False
    smtp_ssl: bool = False
    smtp_timeout_seconds: float = Field(default=5, gt=0, le=10)

    @field_validator("smtp_host")
    @classmethod
    def validate_smtp_host(cls, value: str) -> str:
        if (
            not value
            or any(character.isspace() for character in value)
            or "\x00" in value
        ):
            raise ValueError("SMTP_HOST must be a nonempty host without whitespace")
        return value

    @model_validator(mode="after")
    def validate_smtp_configuration(self) -> "Settings":
        if self.smtp_ssl and self.smtp_starttls:
            raise ValueError("SMTP_SSL and SMTP_STARTTLS cannot both be enabled")
        password = self.smtp_password.get_secret_value()
        if bool(self.smtp_username) != bool(password):
            raise ValueError(
                "SMTP_USERNAME and SMTP_PASSWORD must be supplied together"
            )
        if self.smtp_username and not (self.smtp_ssl or self.smtp_starttls):
            raise ValueError("SMTP authentication requires SSL or STARTTLS")
        return self

    @field_validator("celery_broker_url")
    @classmethod
    def validate_celery_broker(cls, value: str) -> str:
        """Require an explicit nonzero Redis database, separate from cache defaults."""
        try:
            url = urlsplit(value)
            valid = (
                url.scheme in {"redis", "rediss"}
                and bool(url.hostname)
                and (url.port is None or 1 <= url.port <= 65535)
                and int(url.path.removeprefix("/")) >= 1
                and not url.query
                and not url.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(
                "CELERY_BROKER_URL must use redis/rediss with an explicit nonzero "
                "database and no query or fragment"
            )
        return value

    @model_validator(mode="after")
    def validate_jwt_configuration(self) -> "Settings":
        """Require a strong explicit secret outside local development."""
        secret = (
            self.jwt_secret.get_secret_value() if self.jwt_secret is not None else ""
        )
        if not secret.strip():
            if self.environment.lower() != "development":
                raise ValueError("JWT_SECRET must be configured outside development")
            self.jwt_secret = SecretStr(secrets.token_urlsafe(32))
        elif len(secret.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET must contain at least 32 bytes")
        if self.access_token_lifetime_minutes < 1:
            raise ValueError("ACCESS_TOKEN_LIFETIME_MINUTES must be positive")
        if self.refresh_token_lifetime_days < 1:
            raise ValueError("REFRESH_TOKEN_LIFETIME_DAYS must be positive")
        if self.environment.lower() != "development" and self.debug:
            raise ValueError("DEBUG must be disabled outside development")

        return self


@lru_cache
def get_settings() -> Settings:
    """Return one cached settings instance for the current process."""
    return Settings()
