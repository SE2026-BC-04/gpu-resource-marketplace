import base64
import binascii
import re
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, TypeAdapter, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

LogLevel = Literal["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]
_CANONICAL_SERVICE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_SECRET_LABELS = {
    "jwt_secret": "JWT secret",
    "listing_cursor_secret": "Listing cursor secret",
    "jobs_cursor_secret": "Jobs cursor secret",
}


class _Refused(SecretStr):
    """Stands in for a refused value so no diagnostic can hold it; carries a fixed reason."""


def _coerced(adapter: TypeAdapter, value: object) -> object | None:
    """The value as the field type would accept it, or ``None``; the library error is dropped."""
    try:
        return adapter.validate_python(value)
    except ValidationError:
        return None


def _database_url_problem(value: object) -> str | None:
    """Fixed reason a DSN is refused, or ``None``. Never returns or chains any part of it."""
    text = _coerced(TypeAdapter(str), value)
    if text is None:
        return "database URL must be text"
    try:
        url = make_url(text)
    except Exception:
        # SQLAlchemy parser exceptions can include the original URL, including its password.
        return "database URL is invalid"
    if url.drivername != "postgresql+psycopg":
        return "database URL must use the approved postgresql+psycopg driver"
    if not url.host or not url.database:
        return "database URL must include a host and database name"
    return None


def _require_256_bits(value: SecretStr | None, label: str) -> SecretStr | None:
    if value is None:
        return None
    text = value.get_secret_value()
    length = None
    if isinstance(text, str):
        try:
            length = len(text.encode("utf-8"))
        except UnicodeEncodeError:
            pass
    # Raised outside ``except``: the codec error holds the whole secret.
    if length is None:
        raise ValueError(f"{label} must be UTF-8 text")
    if length < 32:
        raise ValueError(f"{label} must contain at least 256 bits (32 UTF-8 bytes)")
    return value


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
    database_url: str = Field(
        default="postgresql+psycopg://gpu_marketplace:local-dev-only-change-me@localhost:5432/gpu_marketplace",
        repr=False,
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
        return _require_256_bits(value, _SECRET_LABELS["jwt_secret"])

    @field_validator("listing_cursor_secret")
    @classmethod
    def validate_listing_cursor_secret(
        cls, value: SecretStr | None
    ) -> SecretStr | None:
        return _require_256_bits(value, _SECRET_LABELS["listing_cursor_secret"])

    @field_validator("jobs_cursor_secret")
    @classmethod
    def validate_jobs_cursor_secret(cls, value: SecretStr | None) -> SecretStr | None:
        return _require_256_bits(value, _SECRET_LABELS["jobs_cursor_secret"])

    @model_validator(mode="before")
    @classmethod
    def mask_sensitive_settings(cls, data: object) -> object:
        """Mask sensitive raw values before field validation so no error can carry them.

        ``hide_input_in_errors`` only covers the rendered text; ``ValidationError.errors()``
        and ``.json()`` still report a field's input. A valid database URL passes through
        unchanged. A non-text callback token becomes an empty secret, which its canonical
        check refuses.
        """
        if not isinstance(data, Mapping):
            return data
        masked = dict(data)

        # The callback token keeps its #106 rule: only plain ``dict`` input is masked.
        value = data.get("simulator_callback_token") if isinstance(data, dict) else None
        if value is not None and not isinstance(value, SecretStr):
            masked["simulator_callback_token"] = SecretStr(value if isinstance(value, str) else "")

        for name, label in _SECRET_LABELS.items():
            value = data.get(name)
            if value is not None:
                secret = _coerced(TypeAdapter(SecretStr), value)
                masked[name] = _Refused(f"{label} must be UTF-8 text") if secret is None else secret

        if "database_url" in data:
            problem = _database_url_problem(data["database_url"])
            if problem is not None:
                masked["database_url"] = _Refused(problem)
        return masked

    @field_validator(*_SECRET_LABELS, "database_url", mode="before")
    @classmethod
    def reject_refused_values(cls, value: object) -> object:
        if isinstance(value, _Refused):
            raise ValueError(value.get_secret_value())
        return value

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
        # Also covers input the masking step does not see, such as ``from_attributes``.
        problem = _database_url_problem(value)
        if problem is not None:
            raise ValueError(problem)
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
