"""Typed settings, options, and results.

Options are what a command was asked to do; results are what it did. Every result
serializes with ``model_dump_json``. No model serializes or prints a secret: ``.env``
values stay out of ``EnvConfig``'s repr and JSON, and passwords are ``SecretStr``.
"""

import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from qdash_cli.domain.enums import Backend, CheckStatus, EnvKey, Profile
from qdash_cli.domain.env import compose_profiles, expand, parse_env, parse_port, placeholder_keys

DEFAULT_ENV_NAME = "qdash"
DEFAULT_UI_PORT = 5714
DEFAULT_TIMEOUT = 600.0
# The image tag init writes when no release can be found on GitHub.
DEFAULT_QDASH_VERSION = "latest"
# compose.yaml's default CLIENT_URL; init leaves it unset unless asked for another.
DEFAULT_CLIENT_URL = "http://localhost:${UI_PORT}"
# compose.yaml's default QDASH_CONFIG_OVERRIDE_PATH, merged over the images' /app/config.
DEFAULT_CONFIG_OVERRIDE_PATH = "./config"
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
    config_override_path: str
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
            config_override_path=expanded(
                EnvKey.QDASH_CONFIG_OVERRIDE_PATH, DEFAULT_CONFIG_OVERRIDE_PATH
            ),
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

    def effective_config_override_path(self, environ: Mapping[str, str]) -> str:
        """The override directory Compose mounts: a shell export wins over ``.env``.

        compose.yaml reads ``${QDASH_CONFIG_OVERRIDE_PATH:-./config}``, so an empty export
        means the default.
        """
        exported = environ.get(EnvKey.QDASH_CONFIG_OVERRIDE_PATH)
        if exported is None:
            return self.config_override_path
        return exported or DEFAULT_CONFIG_OVERRIDE_PATH


class InitOptions(_Frozen):
    """``qdash init``; None means "choose the default".

    Without ``qdash_version`` init pins the latest QDash release on GitHub, or writes
    ``latest`` when none can be found.

    ``source`` is a repository checkout run with its own compose.yaml; init then takes its
    settings and points at its data in place instead of starting empty.
    """

    directory: Path = Path()
    source: Path | None = None
    name: str | None = None
    local: bool = False
    backend: Backend | None = None
    port: int | None = None
    client_url: str | None = None
    qdash_version: str | None = None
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
    """``qdash upgrade``; without ``to``, the latest QDash release on GitHub."""

    directory: Path = Path()
    to: str | None = None
    skip_backup: bool = False
    dry_run: bool = False
    wait: bool = True
    timeout: float = DEFAULT_TIMEOUT
    # Database migrations cannot be reversed automatically, so moving back needs consent.
    allow_downgrade: bool = False
    # Without the target release's compose.yaml, moving to another version needs consent
    # to run this qdash-cli's bundled template instead.
    use_bundled_compose: bool = False
    # Re-apply the target even when the installation already runs it.
    force: bool = False


class SelfUpdateOptions(_Frozen):
    """``qdash self-update``; without ``version``, the latest qdash-cli on PyPI."""

    version: str | None = None
    check: bool = False
    dry_run: bool = False


class ErrorOutput(_Frozen):
    """The ``--json`` document written to standard error when a command fails."""

    error: str
    exit_code: int
    # Warnings raised before the failure; with --json they are only reported here.
    warnings: tuple[str, ...] = ()


class WarningsOutput(_Frozen):
    """The ``--json`` document on standard error when a successful command warned."""

    warnings: tuple[str, ...]


class InitPlan(_Frozen):
    """What ``init`` would write; it holds no secret, so ``--dry-run`` can show it."""

    directory: Path
    env_name: str
    # A plugin backend's name taken from the --from checkout stays a plain string.
    backend: Backend | str
    ui_port: int
    port_was_auto_selected: bool
    busy_default_port: bool
    client_url: str
    qdash_version: str
    profiles: tuple[Profile, ...]
    admin_username: str
    files_to_write: tuple[Path, ...]
    directories_to_create: tuple[Path, ...]
    preserved_keys: tuple[str, ...]
    warnings: tuple[str, ...]
    source: Path | None = None
    # Host directories the installation uses in place, by .env key (init --from).
    linked_paths: dict[str, Path] = Field(default_factory=dict)
    # Files copied into config/, relative to it (init --from).
    config_files: tuple[str, ...] = ()


class InitResult(_Frozen):
    """What ``init`` wrote.

    ``admin_password`` is shown once to a person and never serialized: the JSON names
    ``admin_password_stored_in`` instead, the ``.env`` that holds it as QDASH_ADMIN_PASSWORD.
    """

    directory: Path
    compose_path: Path
    env_path: Path
    data_dirs: tuple[str, ...]
    env_name: str
    backend: Backend | str
    ui_port: int
    qdash_version: str
    profiles: tuple[Profile, ...]
    admin_username: str
    admin_password: SecretStr = Field(exclude=True, repr=False)
    admin_password_stored_in: Path
    busy_default_port: bool = False
    preserved_keys: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    source: Path | None = None
    linked_paths: dict[str, Path] = Field(default_factory=dict)
    config_files: tuple[str, ...] = ()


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


class ServiceStatus(_Frozen):
    """One container of ``docker compose ps``."""

    name: str
    service: str
    state: str
    health: str
    status: str
    published_ports: tuple[int, ...] = ()


class StatusResult(_Frozen):
    """``qdash status --json``: the containers of one installation."""

    directory: Path
    project: str
    services: tuple[ServiceStatus, ...]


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
    # True when the target came from the latest GitHub release rather than --to.
    target_discovered: bool = False
    # True when compose.yaml differs from the target release's and is replaced.
    compose_updated: bool = False
    # Where the target compose.yaml comes from: "release" (GitHub), "bundled" (this
    # qdash-cli), or "installed" (kept, when a same-version upgrade cannot fetch it).
    compose_source: Literal["release", "bundled", "installed"] = "bundled"
    # The target compose.yaml itself; too long for --json, which names compose_source.
    compose_text: str = Field(default="", exclude=True, repr=False)
    # True when the installation already runs the target; nothing is changed.
    already_up_to_date: bool = False
    warnings: tuple[str, ...] = ()
    # The configuration override directory, created when missing.
    config_override_dir: Path | None = None


class UpgradeResult(_Frozen):
    """An upgrade; on failure, ``rollback`` lists the steps back to the previous release."""

    plan: UpgradePlan
    exit_code: int
    already_up_to_date: bool = False
    compose_updated: bool = False
    backup: BackupResult | None = None
    error: str | None = None
    failure: StartupFailure | None = None
    rollback: tuple[str, ...] = ()


class UpdateCheckResult(_Frozen):
    """Whether PyPI has a newer qdash-cli; ``source`` is pypi, cache, or unavailable."""

    current_version: str
    latest_version: str | None
    update_available: bool
    source: str
    checked_at: datetime | None = None


class SelfUpdatePlan(_Frozen):
    """The ``uv`` command that replaces the installed qdash-cli."""

    current_version: str
    target_version: str
    command: tuple[str, ...]
    command_display: str


class SelfUpdateResult(_Frozen):
    """``qdash self-update``; ``updated`` is True only after ``uv`` succeeded."""

    current_version: str
    latest_version: str | None
    update_available: bool
    updated: bool = False
    dry_run: bool = False
    plan: SelfUpdatePlan | None = None
