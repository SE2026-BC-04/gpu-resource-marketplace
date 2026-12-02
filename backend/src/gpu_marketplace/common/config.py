import base64
import binascii
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

LogLevel = Literal["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]
_CANONICAL_SERVICE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GPU_MARKETPLACE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    api_host: str = "0.0.0.0"
    api_port: int = Field(default=8000, ge=1, le=65535)
    database_url: str = (
        "postgresql+psycopg://gpu_marketplace:local-dev-only-change-me@localhost:5432/gpu_marketplace"
    )
    jwt_secret: SecretStr | None = None
    listing_cursor_secret: SecretStr | None = None
    jobs_cursor_secret: SecretStr | None = None
    simulator_callback_token: SecretStr | None = Field(default=None, repr=False)
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    log_level: LogLevel = "INFO"

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("JWT secret must contain at least 256 bits (32 UTF-8 bytes)")
        return value

    @field_validator("listing_cursor_secret")
    @classmethod
    def validate_listing_cursor_secret(
        cls, value: SecretStr | None
    ) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError(
                "Listing cursor secret must contain at least 256 bits (32 UTF-8 bytes)"
            )
        return value

    @field_validator("jobs_cursor_secret")
    @classmethod
    def validate_jobs_cursor_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("Jobs cursor secret must contain at least 256 bits (32 UTF-8 bytes)")
        return value

    @model_validator(mode="before")
    @classmethod
    def mask_simulator_callback_token(cls, data: object) -> object:
        """Mask the raw callback token before field validation so no error can carry it.

        ``hide_input_in_errors`` only covers the rendered text; ``ValidationError.errors()``
        and ``.json()`` still report a field's input. A non-text value becomes an empty
        secret, which the canonical check below refuses. No other setting is touched.
        """
        if isinstance(data, dict):
            value = data.get("simulator_callback_token")
            if value is not None and not isinstance(value, SecretStr):
                masked = SecretStr(value if isinstance(value, str) else "")
                return {**data, "simulator_callback_token": masked}
        return data

    @field_validator("simulator_callback_token")
    @classmethod
    def validate_simulator_callback_token(cls, value: SecretStr | None) -> SecretStr | None:
        """Canonical 32-byte unpadded base64url; entropy is a provisioning responsibility."""
        if value is None:
            # An unprovisioned callback guard stays fail-closed at request time.
            return None
        token = value.get_secret_value()
        message = "simulator callback token must be canonical 32-byte base64url"
        if _CANONICAL_SERVICE_TOKEN.fullmatch(token) is None:
            raise ValueError(message)
        try:
            decoded = base64.b64decode(token + "=", altchars=b"-_", validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(message) from None
        if (
            len(decoded) != 32
            or base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != token
        ):
            raise ValueError(message)
        return value

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        try:
            url = make_url(value)
        except Exception:
            # SQLAlchemy parser exceptions can include the original URL, including its password.
            raise ValueError("database URL is invalid") from None
        if url.drivername != "postgresql+psycopg":
            raise ValueError("database URL must use the approved postgresql+psycopg driver")
        if not url.host or not url.database:
            raise ValueError("database URL must include a host and database name")
        return value

    @field_validator("cors_origins")
    @classmethod
    def validate_cors_origins(cls, origins: list[str]) -> list[str]:
        if not origins:
            raise ValueError("at least one local CORS origin must be configured")
        for origin in origins:
            parsed = urlsplit(origin)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.path not in {"", "/"}:
                raise ValueError("CORS origins must be HTTP(S) origins without a path")
        return origins
