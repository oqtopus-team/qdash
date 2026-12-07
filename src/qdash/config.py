from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Settings for the QDash application."""

    env: str = "dev-fake"
    client_url: str = ""
    api_cors_origins: tuple[str, ...] = ()
    prefect_api_url: str = "http://prefect-server:4200/api"
    slack_bot_token: str = ""
    slack_channel_id: str = ""
    slack_forum_notification: bool = False
    slack_forum_channel_id: str = ""
    # Agent interventions post to their own channel with the same bot token. Everyone in
    # that channel sees the project, chip, targets, and question of every project's
    # intervention, so it is for a deployment-wide audience of experts.
    slack_agent_notification: bool = False
    slack_agent_channel_id: str = ""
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
    ui_port: int = 5714
    # Logging
    log_level: str = "INFO"
    # Timezone
    timezone: str = "Asia/Tokyo"

    @property
    def public_url(self) -> str:
        """Return the browser-facing QDash URL: CLIENT_URL, else the local UI port."""
        return self.client_url.rstrip("/") or f"http://localhost:{self.ui_port}"

    @field_validator("slack_forum_notification", "slack_agent_notification", mode="before")
    @classmethod
    def _empty_str_as_false(cls, value: object) -> object:
        """Treat unset env vars (empty strings) as False for boolean fields."""
        if isinstance(value, str) and value.strip() == "":
            return False
        return value


def resolve_api_cors_origins(settings: Settings) -> list[str]:
    """Resolve allowed CORS origins from explicit settings or local defaults."""
    if settings.api_cors_origins:
        return list(settings.api_cors_origins)
    if settings.client_url:
        return [settings.client_url]
    if settings.env in {"local", "development", "dev"}:
        return [
            f"http://localhost:{settings.ui_port}",
            f"http://127.0.0.1:{settings.ui_port}",
        ]
    return []


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get the application settings."""
    return Settings()
