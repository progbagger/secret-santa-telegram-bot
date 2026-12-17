from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit


class ConfigurationError(RuntimeError):
    """The process configuration is incomplete or invalid."""


@dataclass(frozen=True, slots=True)
class Settings:
    telegram_bot_token: str = field(repr=False)
    backend_api_base_url: str
    token_issuer_url: str
    token_bot_client_secret: str = field(repr=False)
    telegram_api_base_url: str | None = None

    @classmethod
    def from_environment(cls, environment: Mapping[str, str]) -> Settings:
        telegram_api = environment.get("TELEGRAM_API_BASE_URL")
        return cls(
            telegram_bot_token=_required(environment, "TELEGRAM_BOT_TOKEN"),
            backend_api_base_url=_http_origin(_required(environment, "BACKEND_API_BASE_URL"), "BACKEND_API_BASE_URL"),
            token_issuer_url=_http_origin(_required(environment, "TOKEN_ISSUER_URL"), "TOKEN_ISSUER_URL"),
            token_bot_client_secret=_required(environment, "TOKEN_BOT_CLIENT_SECRET"),
            telegram_api_base_url=_http_origin(telegram_api, "TELEGRAM_API_BASE_URL") if telegram_api else None,
        )


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name)
    if value is None or not value.strip():
        raise ConfigurationError(f"Задайте переменную {name}")
    return value


def _http_origin(value: str, name: str) -> str:
    error = ConfigurationError(f"В {name} укажите базовый адрес HTTP(S) без пути и параметров")
    if any(character.isspace() for character in value):
        raise error

    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise error from None

    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or port == 0
        or url.username is not None
        or url.path not in {"", "/"}
        or url.query
        or url.fragment
    ):
        raise error

    return value.rstrip("/")
