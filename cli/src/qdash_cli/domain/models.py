"""Typed settings, options, and results.

Options are what a command was asked to do; results are what it did. Every result
serializes with ``model_dump_json``. No model serializes or prints a secret: ``.env``
values stay out of ``EnvConfig``'s repr and JSON, and passwords are ``SecretStr``.
"""

import re
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from qdash_cli.domain.enums import Backend, CheckStatus, EnvKey, Profile
from qdash_cli.domain.env import compose_profiles, expand, parse_env, parse_port, placeholder_keys

DEFAULT_ENV_NAME = "qdash"
DEFAULT_UI_PORT = 5714
DEFAULT_TIMEOUT = 600.0
AI_SETTINGS = (
    EnvKey.OPENAI_API_KEY,
    EnvKey.ANTHROPIC_API_KEY,
    EnvKey.OPENAI_COMPATIBLE_BASE_URL_CHAT,
)
# Docker Compose project names: lowercase letters, digits, dashes, and underscores,
# starting with a letter or digit. ENV in .env is the project name (compose.yaml `name:`).
_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


def validate_env_name(name: str) -> bool:
    """Return whether ``name`` is a valid Docker Compose project name."""
    # fullmatch, unlike `$`, does not accept a trailing newline.
    return _PROJECT_NAME.fullmatch(name) is not None


def sanitize_env_name(raw: str) -> str:
    """Turn ``raw``, such as a directory name, into a Compose project name, or ``""``."""
    name = re.sub(r"[^a-z0-9_-]+", "-", raw.lower())
    return re.sub(r"-{2,}", "-", name).lstrip("_-").rstrip("-")


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class EnvConfig(_Frozen):
    """The settings of one ``.env``, with Compose's defaults applied.

    ``raw`` holds every value, secrets included, and is excluded from repr and JSON.
    """

    env_name: str
    raw_env_name: str
    backend: str
    ui_port: int | None
    raw_ui_port: str
    qdash_version: str
    mongo_version: str
    client_url: str
    config_path: str
    profiles: tuple[str, ...]
    tunnel_token_set: bool
    ai_configured: bool
    placeholder_keys: tuple[str, ...]
    raw: dict[str, str] = Field(default_factory=dict, repr=False, exclude=True)

    @classmethod
    def from_raw(cls, raw: Mapping[str, str]) -> "EnvConfig":
        """Interpret parsed ``.env`` assignments the way deploy/compose.yaml does."""
        values = dict(raw)

        def get(key: EnvKey) -> str:
            return values.get(key, "")

        def expanded(key: EnvKey, default: str = "") -> str:
            # compose.yaml uses ${KEY:-default}, so an empty value means the default.
            return expand(get(key), values) or default

        return cls(
            env_name=expanded(EnvKey.ENV, DEFAULT_ENV_NAME),
            raw_env_name=get(EnvKey.ENV),
            backend=expanded(EnvKey.DEFAULT_BACKEND, Backend.QUBEX),
            ui_port=parse_port(expanded(EnvKey.UI_PORT, str(DEFAULT_UI_PORT))),
            raw_ui_port=get(EnvKey.UI_PORT),
            qdash_version=get(EnvKey.QDASH_VERSION),
            mongo_version=get(EnvKey.MONGO_VERSION),
            client_url=expanded(EnvKey.CLIENT_URL),
            config_path=expanded(EnvKey.CONFIG_PATH, "./qubex-config"),
            profiles=tuple(compose_profiles(values)),
            tunnel_token_set=bool(get(EnvKey.TUNNEL_TOKEN)),
            ai_configured=any(get(key) for key in AI_SETTINGS),
            placeholder_keys=tuple(placeholder_keys(values)),
            raw=values,
        )

    @classmethod
    def from_text(cls, text: str) -> "EnvConfig":
        """Parse ``.env`` text."""
        return cls.from_raw(parse_env(text))

    def expanded(self, key: EnvKey) -> str:
        """Return the value of ``key`` with ``${...}`` references expanded."""
        return expand(self.raw.get(key, ""), self.raw)


class InitOptions(_Frozen):
    """``qdash init``; None means "choose the default"."""

    directory: Path = Path()
    name: str | None = None
    local: bool = False
    backend: Backend | None = None
    port: int | None = None
    client_url: str | None = None
    qdash_version: str = "latest"
    admin_username: str = "admin"
    profiles: tuple[Profile, ...] = ()
    force: bool = False


class DoctorOptions(_Frozen):
    """``qdash doctor``."""

    directory: Path = Path()
    strict: bool = False


class UpOptions(_Frozen):
    """``qdash up``."""

    directory: Path = Path()
    wait: bool = True
    timeout: float = DEFAULT_TIMEOUT


class DownOptions(_Frozen):
    """``qdash down``."""

    directory: Path = Path()
    volumes: bool = False


class StatusOptions(_Frozen):
    """``qdash status``."""

    directory: Path = Path()


class LogsOptions(_Frozen):
    """``qdash logs``."""

    directory: Path = Path()
    service: str | None = None
    follow: bool = False
    tail: int | None = None


class LsOptions(_Frozen):
    """``qdash ls``; it lists every installation on the host and takes no options."""


class BackupOptions(_Frozen):
    """``qdash backup``; ``out`` is the parent of the timestamped backup directory.

    ``stop_writers`` stops the running API and worker during the dump, so it is consistent.
    """

    directory: Path = Path()
    out: Path | None = None
    dry_run: bool = False
    stop_writers: bool = True


class UpgradeOptions(_Frozen):
    """``qdash upgrade``."""

    directory: Path = Path()
    to: str
    skip_backup: bool = False
    dry_run: bool = False
    wait: bool = True
    timeout: float = DEFAULT_TIMEOUT


class InitResult(_Frozen):
    """What ``init`` wrote; ``admin_password`` is shown once and never serialized."""

    directory: Path
    compose_path: Path
    env_path: Path
    data_dirs: tuple[str, ...]
    env_name: str
    backend: Backend
    ui_port: int
    qdash_version: str
    profiles: tuple[Profile, ...]
    admin_username: str
    admin_password: SecretStr
    busy_default_port: bool = False
    preserved_keys: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


class DoctorCheck(_Frozen):
    """One check; ``detail`` never contains a secret value."""

    name: str
    status: CheckStatus
    detail: str


class DoctorReport(_Frozen):
    """Every check of one installation; serialized with ``by_alias=True``."""

    directory: Path = Field(serialization_alias="dir")
    ok: bool
    checks: tuple[DoctorCheck, ...]


class InstanceSummary(_Frozen):
    """One installation in ``qdash ls``; ``-`` marks an unknown value."""

    name: str
    status: str
    version: str
    backend: str
    port: str
    directory: str


class StartupFailure(_Frozen):
    """The API log after a failed start, with hints for the failures it matches."""

    reason: str
    logs: str
    hints: tuple[str, ...]


class LifecycleResult(_Frozen):
    """``down``, ``status``, or ``logs``: the exit status of the ``docker compose`` command."""

    exit_code: int


class UpResult(_Frozen):
    """``qdash up``: the ``docker compose up`` status and, when waited for, the health."""

    exit_code: int
    health_url: str | None = None
    healthy: bool | None = None
    failure: StartupFailure | None = None


class BackupPlan(_Frozen):
    """The files a backup writes and the dump command, which holds no password.

    With ``stop_writers``, those of ``writer_services`` that are running are stopped for
    the dump and started again afterwards, even when the dump fails.
    """

    target: Path
    env_copy: Path
    compose_copy: Path
    archive: Path
    dump_command: tuple[str, ...]
    dump_display: str
    stop_writers: bool
    writer_services: tuple[str, ...]
    stop_display: str
    start_display: str


class BackupResult(_Frozen):
    """A backup; ``executed`` is False for ``--dry-run``."""

    plan: BackupPlan
    executed: bool
    stopped_services: tuple[str, ...] = ()


class UpgradePlan(_Frozen):
    """The steps of an upgrade; ``MONGO_VERSION`` is never among the changes."""

    directory: Path
    previous_version: str
    target_version: str
    mongo_version: str
    backup: BackupPlan | None
    pull_display: str
    up_display: str
    wait: bool


class UpgradeResult(_Frozen):
    """An upgrade; on failure, ``rollback`` lists the steps back to the previous release."""

    plan: UpgradePlan
    exit_code: int
    backup: BackupResult | None = None
    error: str | None = None
    failure: StartupFailure | None = None
    rollback: tuple[str, ...] = ()
