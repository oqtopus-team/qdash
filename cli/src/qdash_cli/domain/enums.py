"""Closed sets of values shared by every layer."""

from enum import IntEnum, StrEnum


class Backend(StrEnum):
    """The device backend: qubex for hardware, qubex_emulator for the virtual device."""

    QUBEX = "qubex"
    QUBEX_EMULATOR = "qubex_emulator"


class Profile(StrEnum):
    """Optional Compose profiles of deploy/compose.yaml."""

    AGENT = "agent"
    TUNNEL = "tunnel"


class CheckStatus(StrEnum):
    """The outcome of one ``qdash doctor`` check."""

    OK = "ok"
    WARN = "warn"
    FAIL = "fail"


class ExitCode(IntEnum):
    """Exit statuses of ``qdash``; wrapped ``docker compose`` failures pass theirs through."""

    OK = 0
    ERROR = 1
    USAGE = 2
    INTERRUPTED = 130


class EnvKey(StrEnum):
    """The ``.env`` settings the CLI reads or writes."""

    QDASH_VERSION = "QDASH_VERSION"
    ENV = "ENV"
    DEFAULT_BACKEND = "DEFAULT_BACKEND"
    UI_PORT = "UI_PORT"
    CLIENT_URL = "CLIENT_URL"
    QDASH_ADMIN_USERNAME = "QDASH_ADMIN_USERNAME"
    QDASH_ADMIN_PASSWORD = "QDASH_ADMIN_PASSWORD"
    MONGO_VERSION = "MONGO_VERSION"
    MONGO_INITDB_ROOT_USERNAME = "MONGO_INITDB_ROOT_USERNAME"
    MONGO_INITDB_ROOT_PASSWORD = "MONGO_INITDB_ROOT_PASSWORD"
    POSTGRES_USER = "POSTGRES_USER"
    POSTGRES_PASSWORD = "POSTGRES_PASSWORD"
    POSTGRES_DB = "POSTGRES_DB"
    COMPOSE_PROFILES = "COMPOSE_PROFILES"
    MONGO_DATA_PATH = "MONGO_DATA_PATH"
    POSTGRES_DATA_PATH = "POSTGRES_DATA_PATH"
    CALIB_DATA_PATH = "CALIB_DATA_PATH"
    CONFIG_PATH = "CONFIG_PATH"
    QDASH_CONFIG_OVERRIDE_PATH = "QDASH_CONFIG_OVERRIDE_PATH"
    COPILOT_CONFIG_PATH = "COPILOT_CONFIG_PATH"
    TUNNEL_TOKEN = "TUNNEL_TOKEN"
    OPENAI_API_KEY = "OPENAI_API_KEY"
    ANTHROPIC_API_KEY = "ANTHROPIC_API_KEY"
    OPENAI_COMPATIBLE_BASE_URL_CHAT = "OPENAI_COMPATIBLE_BASE_URL_CHAT"
