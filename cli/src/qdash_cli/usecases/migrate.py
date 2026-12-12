"""``qdash init --from``: take over a repository checkout run with its own compose.yaml.

The new installation keeps the checkout's settings and uses its host data where it is:
the database and calibration directories become absolute paths into the checkout, so no
file moves and either stack can run on the same data, one at a time. Configuration the
checkout changed under ``config/`` is copied into the installation's ``config/``, which
the images merge over their bundled configuration.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from qdash_cli.domain.enums import Backend, EnvKey, Profile
from qdash_cli.domain.env import (
    compose_profiles,
    env_quotes,
    literal_quote,
    parse_port,
    resolve_env,
)
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import AI_SETTINGS, DEFAULT_UI_PORT, validate_env_name
from qdash_cli.infra.git import changed_files

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash_cli.domain.models import InitOptions
    from qdash_cli.infra.runtime import RuntimeContext

CONFIG_DIR = "config"
# The repository compose.yaml's defaults, which applied where the checkout's .env is silent.
SOURCE_ENV_NAME = "default"
SOURCE_DATA_PATHS = (
    (EnvKey.MONGO_DATA_PATH, "./mongo_data/data/db"),
    (EnvKey.POSTGRES_DATA_PATH, "./postgres_data"),
    (EnvKey.CALIB_DATA_PATH, "./calib_data"),
    (EnvKey.CONFIG_PATH, "./config/qubex-config"),
)
SOURCE_OVERRIDE_PATH = "./config.local"
# The databases were initialized with these accounts when the checkout's .env had none.
SOURCE_DATABASE_DEFAULTS = (
    (EnvKey.MONGO_INITDB_ROOT_USERNAME, "root"),
    (EnvKey.MONGO_INITDB_ROOT_PASSWORD, "example"),
    (EnvKey.POSTGRES_USER, "postgres"),
    (EnvKey.POSTGRES_PASSWORD, "prefect"),
    (EnvKey.POSTGRES_DB, "prefect"),
)
# Settings init decides from its own options, falling back to the checkout's values.
DECIDED_KEYS = frozenset(
    {
        EnvKey.QDASH_VERSION,
        EnvKey.ENV,
        EnvKey.UI_PORT,
        EnvKey.DEFAULT_BACKEND,
        EnvKey.CLIENT_URL,
        EnvKey.COMPOSE_PROFILES,
        EnvKey.QDASH_CONFIG_OVERRIDE_PATH,
    }
)
# Settings that name the checkout's source tree, which the images do not mount.
SOURCE_TREE_KEYS = frozenset({"CALIB_TASKS_PATH", "CALIBTASKS_PATH", "KNOWLEDGE_REPO_URL"})
# Directories of config/ the override layer does not read, or that hold host data.
SKIPPED_CONFIG_DIRS = frozenset({"caddy", "qubex-config"})
# Where the services read default_backend when DEFAULT_BACKEND is unset.
PLUGINS_CONFIG = "app/plugins.yaml"


@dataclass(frozen=True)
class Migration:
    """What ``init --from`` takes from the checkout; ``values`` go into the new ``.env``."""

    source: Path
    env_name: str
    backend: Backend | str
    ui_port: int
    client_url: str | None
    profiles: tuple[Profile, ...]
    raw_profiles: str
    values: dict[str, str]
    quotes: dict[str, str | None]
    linked_paths: dict[str, Path]
    # Files to copy: (source file, path relative to the new config/), later ones win.
    config_files: tuple[tuple[Path, str], ...]
    warnings: tuple[str, ...]


def _absolute(source: Path, value: str) -> Path:
    """Resolve a host path from the checkout's ``.env`` the way its compose.yaml did."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else Path(os.path.normpath(source / path))


def _read_source_env(source: Path) -> str:
    if not source.is_dir():
        raise CliError(f"--from {source} is not a directory")
    env_path = source / ".env"
    if not env_path.is_file():
        raise CliError(
            f"{env_path} not found; --from expects a QDash checkout that was started with "
            "its own compose.yaml and .env"
        )
    try:
        return env_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise CliError(f"cannot read {env_path}: {err}") from err


def _compose_value(key: str, env: Mapping[str, str], environ: Mapping[str, str]) -> str:
    """The value the checkout's compose.yaml reads for ``key``: the shell's export wins."""
    return environ[key] if key in environ else env.get(key, "")


def _env_name(options: InitOptions, env: Mapping[str, str]) -> str:
    if options.name is not None:
        return options.name
    name = env.get(EnvKey.ENV, "") or SOURCE_ENV_NAME
    if not validate_env_name(name):
        raise CliError(
            f"ENV={name!r} in the --from .env is not a valid Compose project name; "
            "pass --name <name>"
        )
    return name


def _ui_port(options: InitOptions, env: Mapping[str, str]) -> int:
    if options.port is not None:
        return options.port
    value = env.get(EnvKey.UI_PORT, "") or str(DEFAULT_UI_PORT)
    port = parse_port(value)
    if port is None:
        raise CliError(f"UI_PORT={value!r} in the --from .env is not a port; pass --port <PORT>")
    return port


def _profiles(options: InitOptions, env: Mapping[str, str]) -> tuple[tuple[Profile, ...], str]:
    """Return the known profiles and the COMPOSE_PROFILES value to write."""
    if options.profiles:
        chosen = tuple(sorted(set(options.profiles)))
        return chosen, ",".join(chosen)
    names = compose_profiles(env)
    known = tuple(sorted({Profile(name) for name in names if name in tuple(Profile)}))
    return known, ",".join(names)


def _config_files(
    runtime: RuntimeContext, source: Path, warnings: list[str]
) -> list[tuple[Path, str]]:
    """Return the files the checkout added or changed under ``config/``."""
    config_root = source / CONFIG_DIR
    changed = changed_files(runtime, source, CONFIG_DIR)
    if changed is None:
        warnings.append(
            f"cannot tell which files under {config_root} were changed ({source} is not a git "
            "checkout, or git is not installed); copy the files you changed into the new "
            "config/ yourself"
        )
        return []
    files: list[tuple[Path, str]] = []
    for path in changed:
        try:
            relative = path.relative_to(config_root)
        except ValueError:
            continue
        if relative.parts[0] in SKIPPED_CONFIG_DIRS or not path.is_file():
            continue
        files.append((path, relative.as_posix()))
    return files


def _override_files(directory: Path) -> list[tuple[Path, str]]:
    """Return every file of a configuration override directory."""
    if not directory.is_dir():
        return []
    return [
        (path, path.relative_to(directory).as_posix())
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    ]


def _yaml_default_backend(path: Path, warnings: list[str]) -> str | None:
    """``default_backend`` of a plugins.yaml, or None when the file does not set it."""
    if not path.is_file():
        return None
    try:
        data: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError) as err:
        warnings.append(f"cannot read default_backend from {path}: {type(err).__name__}")
        return None
    if not isinstance(data, dict):
        return None
    value: object = data.get("default_backend")
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _backend(
    options: InitOptions,
    env: Mapping[str, str],
    plugins_files: tuple[Path, ...],
    warnings: list[str],
) -> Backend | str:
    """The chosen backend; the checkout may name a plugin backend outside ``Backend``.

    Without ``--backend`` or DEFAULT_BACKEND, the services fell back to ``default_backend``
    in the checkout's plugins.yaml, the override layer's file winning, so that is kept.
    """
    if options.backend is not None:
        return options.backend
    value = env.get(EnvKey.DEFAULT_BACKEND, "")
    if not value:
        for path in reversed(plugins_files):
            value = _yaml_default_backend(path, warnings) or ""
            if value:
                break
    if not value:
        # The repository's config/app/plugins.yaml defaults to qubex too.
        return Backend.QUBEX
    return Backend(value) if value in tuple(Backend) else value


def read_migration(options: InitOptions, runtime: RuntimeContext) -> Migration:
    """Read the checkout ``options.source`` names; this changes nothing."""
    if options.source is None:
        raise CliError("init --from needs a checkout directory")
    source = options.source.expanduser().resolve()
    text = _read_source_env(source)
    # References resolved now: copied keys land at the template's positions, where a
    # setting defined later in the new .env would read as empty.
    env = resolve_env(text, runtime.environ)
    source_quotes = env_quotes(text)
    quotes: dict[str, str | None] = {}
    warnings: list[str] = []

    values: dict[str, str] = {}
    for key, value in env.items():
        if not value or key in DECIDED_KEYS or key in SOURCE_TREE_KEYS:
            continue
        values[key] = value
        # A resolved value is literal; only one holding $ needs other quotes than before.
        quotes[key] = literal_quote(value) or source_quotes.get(key)
    for key, default in SOURCE_DATABASE_DEFAULTS:
        values.setdefault(key, default)
    if not env.get(EnvKey.QDASH_ADMIN_PASSWORD, ""):
        warnings.append(
            "the --from .env sets no QDASH_ADMIN_PASSWORD; the existing administrator keeps "
            "its password, and the generated one applies only if that account is missing"
        )

    def host_path(key: str, default: str) -> Path:
        return _absolute(source, _compose_value(key, env, runtime.environ) or default)

    linked: dict[str, Path] = {}
    for key, default in SOURCE_DATA_PATHS:
        path = host_path(key, default)
        values[key] = str(path)
        quotes[key] = literal_quote(str(path))
        linked[key] = path

    files = _config_files(runtime, source, warnings)
    override = host_path(EnvKey.QDASH_CONFIG_OVERRIDE_PATH, SOURCE_OVERRIDE_PATH)
    if override.is_relative_to(source):
        # Copied: the new installation must not depend on files inside the checkout.
        changed = {relative for _, relative in files}
        extra = _override_files(override)
        for _, relative in extra:
            if relative in changed:
                warnings.append(
                    f"config/{relative} is changed in the checkout and also in {override}; "
                    f"the copy from {override} wins, so merge the two by hand"
                )
        files += extra
    else:
        values[EnvKey.QDASH_CONFIG_OVERRIDE_PATH] = str(override)
        quotes[EnvKey.QDASH_CONFIG_OVERRIDE_PATH] = literal_quote(str(override))
        linked[EnvKey.QDASH_CONFIG_OVERRIDE_PATH] = override
        if files:
            warnings.append(
                f"QDASH_CONFIG_OVERRIDE_PATH stays {override}, so the changed files copied into "
                f"the new config/ take effect only after you merge them into {override}"
            )

    plugins_files = (source / CONFIG_DIR / PLUGINS_CONFIG, override / PLUGINS_CONFIG)
    backend = _backend(options, env, plugins_files, warnings)
    profiles, raw_profiles = _profiles(options, env)
    if Profile.AGENT not in profiles and any(env.get(key) for key in AI_SETTINGS):
        warnings.append(
            "the checkout's compose.yaml runs the Agent without a profile; pass "
            "--profile agent to keep it, as the prebuilt-image stack needs that profile"
        )
    client_url = options.client_url or env.get(EnvKey.CLIENT_URL) or None
    return Migration(
        source=source,
        env_name=_env_name(options, env),
        backend=backend,
        ui_port=_ui_port(options, env),
        client_url=client_url,
        profiles=profiles,
        raw_profiles=raw_profiles,
        values=values,
        quotes={key: quotes.get(key) for key in values},
        linked_paths=linked,
        config_files=tuple(files),
        warnings=tuple(warnings),
    )
