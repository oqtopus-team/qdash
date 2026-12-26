from functools import lru_cache

from pydantic import field_validator
from pydantic_core import PydanticUseDefault
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Settings for the QDash application."""

    env: str = "dev"
    client_url: str = ""
    # The host of public_url without CLIENT_URL; ``qdash server start`` sets the one it prints.
    qdash_public_host: str = "localhost"
    # The browser-facing Prefect UI; empty means /prefect of the QDash URL, where Caddy serves
    # it. ``qdash server start --no-proxy`` sets it to its own Prefect server.
    qdash_prefect_public_url: str = ""
    api_cors_origins: tuple[str, ...] = ()
    prefect_api_url: str = "http://prefect-server:4200/api"
    # Host paths of the data directories; compose.yaml uses the same defaults.
    postgres_data_path: str = "./postgres_data"
    mongo_data_path: str = "./mongo_data/data/db"
    calib_data_path: str = "./calib_data"
    # MongoDB
    mongo_db_name: str = "qdash"  # MongoDB database name
    # Ports
    mongo_port: int = 27017
    mongo_express_port: int = 8081
    postgres_port: int = 5432
    prefect_port: int = 4200
    api_port: int = 5715
    # The port browsers open (QDASH_PORT); unset falls back to the legacy UI_PORT.
    qdash_port: int | None = None
    ui_port: int = 5714
    # Logging
    log_level: str = "INFO"
    # Timezone
    timezone: str = "Asia/Tokyo"

    @field_validator("qdash_port", "ui_port", mode="before")
    @classmethod
    def _blank_port_is_unset(cls, value: object) -> object:
        """A blank port means unset, as in Docker Compose and ``qdash server start``."""
        if isinstance(value, str) and not value.strip():
            raise PydanticUseDefault
        return value

    @property
    def public_port(self) -> int:
        """Return the port browsers open: QDASH_PORT, else the legacy UI_PORT."""
        return self.qdash_port if self.qdash_port is not None else self.ui_port

    @property
    def public_url(self) -> str:
        """Return the browser-facing QDash URL: CLIENT_URL, else the public port on this host."""
        return self.client_url.rstrip("/") or f"http://{self.qdash_public_host}:{self.public_port}"

    @property
    def prefect_public_url(self) -> str:
        """Return the browser-facing Prefect UI URL: QDASH_PREFECT_PUBLIC_URL, else /prefect."""
        return self.qdash_prefect_public_url.rstrip("/") or f"{self.public_url}/prefect"


def resolve_api_cors_origins(settings: Settings) -> list[str]:
    """Resolve allowed CORS origins from explicit settings or local defaults."""
    if settings.api_cors_origins:
        return list(settings.api_cors_origins)
    if settings.client_url:
        return [settings.client_url]
    if settings.env in {"local", "development", "dev"}:
        return [
            f"http://localhost:{settings.public_port}",
            f"http://127.0.0.1:{settings.public_port}",
        ]
    return []


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get the application settings."""
    return Settings()
