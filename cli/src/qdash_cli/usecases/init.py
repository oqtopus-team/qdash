"""``qdash init``: write ``compose.yaml`` and a ``.env`` with generated secrets.

With ``--from`` the settings and host data come from a repository checkout instead
(see :mod:`qdash_cli.usecases.migrate`).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from qdash_cli.domain.enums import Backend, EnvKey
from qdash_cli.domain.env import (
    PLACEHOLDER,
    env_quotes,
    generate_secret,
    parse_port,
    update_env_text,
)
from qdash_cli.domain.errors import CliError
from qdash_cli.domain.models import (
    DEFAULT_CLIENT_URL,
    DEFAULT_ENV_NAME,
    DEFAULT_UI_PORT,
    EnvConfig,
    InitOptions,
    InitPlan,
    InitResult,
    sanitize_env_name,
    validate_env_name,
)
from qdash_cli.infra.docker import list_compose_projects, name_conflict
from qdash_cli.infra.project import Project
from qdash_cli.infra.templates import compose_template, env_template
from qdash_cli.usecases.migrate import (
    COMPOSE_OVERRIDE_HEADER,
    CONFIG_DIR,
    Migration,
    read_migration,
)

COMPOSE_OVERRIDE = "compose.override.yaml"

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash_cli.infra.runtime import RuntimeContext

# config/ is the default QDASH_CONFIG_OVERRIDE_PATH; created here so Docker does not create
# it owned by root on the first `up`.
DATA_DIRS = ("mongo_data/data/db", "postgres_data", "calib_data", "qubex-config", "config")
LOCAL_ENV_NAME = "qdash-local"
PORT_SCAN = 100
NAME_RULE = "use lowercase letters, digits, '-' and '_', starting with a letter or digit"
# Where the databases keep their files, with compose.yaml's defaults.
DATABASE_PATHS = (
    (EnvKey.MONGO_DATA_PATH, "./mongo_data/data/db"),
    (EnvKey.POSTGRES_DATA_PATH, "./postgres_data"),
)
# Settings existing database files depend on: where they are, the accounts they were
# created with, and the MongoDB release that wrote them. `init --force` keeps them when
# such files exist.
PRESERVED_KEYS = (
    EnvKey.MONGO_DATA_PATH,
    EnvKey.POSTGRES_DATA_PATH,
    EnvKey.MONGO_VERSION,
    EnvKey.MONGO_INITDB_ROOT_USERNAME,
    EnvKey.MONGO_INITDB_ROOT_PASSWORD,
    EnvKey.POSTGRES_USER,
    EnvKey.POSTGRES_PASSWORD,
    EnvKey.POSTGRES_DB,
)


def default_env_name(directory: Path, *, local: bool) -> str:
    """Return the Compose project name for an installation in ``directory``.

    An explicit directory names the project after itself, so two installations in
    different directories get different names without any flag.
    """
    fallback = LOCAL_ENV_NAME if local else DEFAULT_ENV_NAME
    if directory == Path():
        return fallback
    return sanitize_env_name(directory.expanduser().resolve().name) or fallback


def first_free_port(runtime: RuntimeContext, start: int = DEFAULT_UI_PORT) -> int | None:
    """Return the first port from ``start`` that nothing listens on, or None."""
    for port in range(start, min(start + PORT_SCAN, 65536)):
        if not runtime.port_in_use(port):
            return port
    return None


def ensure_writable(directory: Path, *, force: bool) -> Project:
    """Return the project in ``directory``; fail if it has files and ``force`` is off."""
    project = Project.at(directory)
    existing = [p.name for p in (project.compose_path, project.env_path) if p.exists()]
    if existing and not force:
        raise CliError(
            f"{', '.join(existing)} already exists in {project.root}; pass --force to overwrite"
        )
    return project


def _env_name(options: InitOptions) -> str:
    if options.name is None:
        return default_env_name(options.directory, local=options.local)
    if not validate_env_name(options.name):
        raise CliError(f"invalid --name {options.name!r}; {NAME_RULE}")
    return options.name


def _port(options: InitOptions, runtime: RuntimeContext, warnings: list[str]) -> tuple[int, bool]:
    """Return the UI port and whether the default port was busy."""
    if options.port is None:
        free = first_free_port(runtime)
        if free is None:
            last = DEFAULT_UI_PORT + PORT_SCAN - 1
            warnings.append(
                f"ports {DEFAULT_UI_PORT}-{last} are all in use; using {DEFAULT_UI_PORT}"
            )
            return DEFAULT_UI_PORT, False
        return free, free != DEFAULT_UI_PORT
    if parse_port(str(options.port)) is None:
        raise CliError(f"invalid port {options.port}; use 1-65535")
    if runtime.port_in_use(options.port):
        warnings.append(f"port {options.port} is in use now; `qdash up` fails until it is free")
    return options.port, False


def _check_name_is_free(
    runtime: RuntimeContext,
    project: Project,
    name: str,
    warnings: list[str],
    source: Path | None = None,
) -> None:
    """Fail when another installation on this host already uses the project name.

    The ``--from`` checkout may hold the name: the new installation takes it over, so its
    named volumes, such as the Agent's conversations, stay with it.
    """
    projects = list_compose_projects(runtime)
    if projects is None:
        return
    other = name_conflict(projects, name, project)
    if other is None:
        return
    if source is not None and other.directory is not None and other.directory.resolve() == source:
        warnings.append(
            f"Compose project {name!r} is still registered for {source}; run "
            f"`docker compose down` there before `qdash up`, so the two stacks never use the "
            "same data at once"
        )
        return
    # Without a Compose file path the owner is unknown; refuse rather than risk sharing it.
    where = (
        f"for {other.directory}"
        if other.directory is not None
        else "on this host (Docker reports no Compose file for it)"
    )
    raise CliError(
        f"Compose project {name!r} already exists {where}; "
        "pass --name <unique-name> to run another installation on this host"
    )


@dataclass(frozen=True)
class Preserved:
    """Settings kept from an existing ``.env``, with the quotes they were written with."""

    values: dict[str, str] = field(default_factory=dict)
    quotes: dict[str, str | None] = field(default_factory=dict)
    data_paths: tuple[Path, ...] = ()


def database_paths(project: Project, config: EnvConfig) -> tuple[Path, ...]:
    """Return the database directories ``config`` points at, resolved like Compose does."""
    paths: list[Path] = []
    for key, default in DATABASE_PATHS:
        path = Path(config.expanded(key) or default).expanduser()
        paths.append(path if path.is_absolute() else project.root / path)
    return tuple(paths)


def _populated(path: Path) -> bool:
    try:
        return path.is_dir() and any(path.iterdir())
    except OSError:
        # Database files are often owned by the container's user; unreadable means present.
        return True


def preserved_settings(project: Project, admin_username: str) -> Preserved:
    """Return the database settings to keep from an existing ``.env``.

    Regenerating them would lock QDash out of the data already on disk, so they are kept
    when ``.env`` exists and a database directory it points at (MONGO_DATA_PATH,
    POSTGRES_DATA_PATH, or their defaults) has files. Empty and ``change-me`` values are
    not kept. The API creates the administrator only when the account is missing, so the
    existing password is kept too while the username stays the same.
    """
    if not project.env_path.is_file():
        return Preserved()
    try:
        text = project.env_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise CliError(
            f"cannot read the existing {project.env_path} to keep its database credentials: {err}"
        ) from err
    config = EnvConfig.from_text(text)
    populated = tuple(path for path in database_paths(project, config) if _populated(path))
    if not populated:
        return Preserved()
    keys: list[str] = list(PRESERVED_KEYS)
    # The API strips the username before it looks the account up.
    if config.raw.get(EnvKey.QDASH_ADMIN_USERNAME, "").strip() == admin_username.strip():
        keys.append(EnvKey.QDASH_ADMIN_PASSWORD)
    values: dict[str, str] = {}
    for key in keys:
        value = config.raw.get(key, "")
        if value and PLACEHOLDER not in value:
            values[key] = value
    quotes = env_quotes(text)
    return Preserved(
        values=values,
        quotes={key: quotes.get(key) for key in values},
        data_paths=populated,
    )


@dataclass(frozen=True)
class _Prepared:
    plan: InitPlan
    project: Project
    preserved: Preserved
    migration: Migration | None = None


def _check_config_destinations(project: Project, relatives: Sequence[str]) -> None:
    """Fail unless every copy into ``config/`` stays inside it.

    A symlinked ``config/``, or a symlinked directory under it, could otherwise send a copy
    to a file outside the installation, so this runs before init writes anything. A link
    that resolves inside ``config/`` is allowed for directories; a destination file that is
    itself a link is not, since the copy would write through it.
    """
    config_root = project.root / CONFIG_DIR
    if config_root.is_symlink():
        real_config, real_project = config_root.resolve(), project.root.resolve()
        # A link to the installation itself would let a copy replace .env or compose.yaml.
        if real_config == real_project or not real_config.is_relative_to(real_project):
            raise CliError(
                f"{config_root} is a symbolic link to {real_config}, not to a directory inside "
                f"{project.root}; remove it before init --from copies configuration into it"
            )
    if config_root.exists() and not config_root.is_dir():
        raise CliError(f"{config_root} is not a directory; remove it before init --from")
    real_root = config_root.resolve()
    for relative in relatives:
        parts = Path(relative).parts
        if not parts or ".." in parts or Path(relative).is_absolute():
            raise CliError(f"refusing to copy configuration to {config_root / relative}")
        current = config_root
        for part in parts[:-1]:
            current = current / part
            if current.is_symlink() and not current.resolve().is_relative_to(real_root):
                raise CliError(
                    f"{current} is a symbolic link to {current.resolve()}, outside "
                    f"{config_root}; init --from would write config/{relative} there"
                )
            if current.exists() and not current.is_dir():
                raise CliError(
                    f"{current} is not a directory; remove it before init --from copies "
                    f"config/{relative}"
                )
        destination = config_root / relative
        if destination.is_symlink():
            raise CliError(
                f"{destination} is a symbolic link; remove it before init --from copies "
                f"config/{relative}"
            )
        # shutil.copy2 would write into a directory, possibly through a link inside it.
        if destination.is_dir():
            raise CliError(
                f"{destination} is a directory; remove it before init --from copies "
                f"config/{relative}"
            )


def _is_generated_override(path: Path) -> bool:
    """Whether ``path`` is a regular compose.override.yaml an earlier ``init --from`` wrote.

    A link is never read, so its target cannot be mistaken for the generated file.
    """
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open(encoding="utf-8") as file:
            head = file.read(len(COMPOSE_OVERRIDE_HEADER))
    except (OSError, UnicodeDecodeError):
        return False
    return head == COMPOSE_OVERRIDE_HEADER


def _prepare_migration(
    options: InitOptions, runtime: RuntimeContext, project: Project
) -> _Prepared:
    """Decide every setting of ``init --from``, without writing anything."""
    migration = read_migration(options, runtime)
    if migration.source == project.root:
        raise CliError("--from must name the checkout, not the new installation directory")
    if options.name is not None and not validate_env_name(options.name):
        raise CliError(f"invalid --name {options.name!r}; {NAME_RULE}")
    warnings = list(migration.warnings)
    if parse_port(str(migration.ui_port)) is None:
        raise CliError(f"invalid port {migration.ui_port}; use 1-65535")
    if runtime.port_in_use(migration.ui_port):
        warnings.append(
            f"port {migration.ui_port} is in use now; stop the checkout's stack, or "
            "`qdash up` fails until it is free"
        )
    _check_name_is_free(runtime, project, migration.env_name, warnings, migration.source)
    _check_config_destinations(project, [relative for _, relative in migration.config_files])
    files_to_write = [project.compose_path, project.env_path]
    files_to_remove: list[Path] = []
    override_path = project.root / COMPOSE_OVERRIDE
    if migration.compose_override is None and _is_generated_override(override_path):
        # Its mounts belong to the checkout an earlier init --from read, not to this one.
        if not options.force:
            raise CliError(
                f"{override_path} holds the host mounts an earlier init --from wrote for "
                "another checkout; pass --force to remove it"
            )
        files_to_remove.append(override_path)
    if migration.compose_override is not None:
        # Writing follows a link, even a dangling one exists() misses, out of the directory.
        if override_path.is_symlink() or override_path.is_dir():
            kind = "a symbolic link" if override_path.is_symlink() else "a directory"
            raise CliError(
                f"{override_path} is {kind}; remove it before init --from writes {COMPOSE_OVERRIDE}"
            )
        if override_path.exists() and not options.force:
            raise CliError(
                f"{COMPOSE_OVERRIDE} already exists in {project.root}; init --from would write "
                "the checkout's host mounts there, so merge them by hand or pass --force"
            )
        files_to_write.append(override_path)
    plan = InitPlan(
        directory=project.root,
        env_name=migration.env_name,
        backend=migration.backend,
        ui_port=migration.ui_port,
        port_was_auto_selected=False,
        busy_default_port=False,
        client_url=migration.client_url or DEFAULT_CLIENT_URL,
        qdash_version=options.qdash_version,
        profiles=migration.profiles,
        admin_username=migration.values.get(EnvKey.QDASH_ADMIN_USERNAME, options.admin_username),
        files_to_write=tuple(files_to_write),
        files_to_remove=tuple(files_to_remove),
        directories_to_create=(project.root / CONFIG_DIR,),
        preserved_keys=tuple(sorted(migration.values)),
        warnings=tuple(warnings),
        source=migration.source,
        linked_paths=migration.linked_paths,
        config_files=tuple(dict.fromkeys(relative for _, relative in migration.config_files)),
    )
    return _Prepared(plan=plan, project=project, preserved=Preserved(), migration=migration)


def _prepare(options: InitOptions, runtime: RuntimeContext) -> _Prepared:
    """Validate ``options`` and decide every setting, without writing anything."""
    project = ensure_writable(options.directory, force=options.force)
    if options.source is not None:
        return _prepare_migration(options, runtime, project)
    env_name = _env_name(options)
    backend = options.backend or (Backend.QUBEX_EMULATOR if options.local else Backend.QUBEX)
    warnings: list[str] = []
    port, busy_default_port = _port(options, runtime, warnings)
    _check_name_is_free(runtime, project, env_name, warnings)
    preserved = (
        preserved_settings(project, options.admin_username) if options.force else Preserved()
    )
    if preserved.values:
        where = " and ".join(str(path) for path in preserved.data_paths)
        warnings.append(
            f"kept {', '.join(preserved.values)} from the existing .env, because {where} "
            "already holds data written with them"
        )
    plan = InitPlan(
        directory=project.root,
        env_name=env_name,
        backend=backend,
        ui_port=port,
        port_was_auto_selected=options.port is None,
        busy_default_port=busy_default_port,
        client_url=options.client_url or DEFAULT_CLIENT_URL,
        qdash_version=options.qdash_version,
        profiles=tuple(sorted(set(options.profiles))),
        admin_username=options.admin_username,
        files_to_write=(project.compose_path, project.env_path),
        directories_to_create=tuple(project.root / name for name in DATA_DIRS),
        preserved_keys=tuple(preserved.values),
        warnings=tuple(warnings),
    )
    return _Prepared(plan=plan, project=project, preserved=preserved)


def plan_init(options: InitOptions, runtime: RuntimeContext) -> InitPlan:
    """Return what ``run_init`` would write; it holds no secret and changes nothing."""
    return _prepare(options, runtime).plan


def run_init(options: InitOptions, runtime: RuntimeContext) -> InitResult:
    """Create the installation files."""
    prepared = _prepare(options, runtime)
    plan, project, preserved = prepared.plan, prepared.project, prepared.preserved
    migration = prepared.migration
    updates: dict[str, str] = {
        EnvKey.QDASH_VERSION: plan.qdash_version,
        EnvKey.ENV: plan.env_name,
        EnvKey.DEFAULT_BACKEND: plan.backend,
        EnvKey.UI_PORT: str(plan.ui_port),
        EnvKey.QDASH_ADMIN_USERNAME: plan.admin_username,
        EnvKey.QDASH_ADMIN_PASSWORD: generate_secret(),
        EnvKey.MONGO_INITDB_ROOT_PASSWORD: generate_secret(),
        EnvKey.POSTGRES_PASSWORD: generate_secret(),
    }
    if options.client_url is not None:
        updates[EnvKey.CLIENT_URL] = options.client_url
    if plan.profiles:
        updates[EnvKey.COMPOSE_PROFILES] = ",".join(plan.profiles)
    updates.update(preserved.values)
    quotes = dict(preserved.quotes)
    if migration is not None:
        if migration.client_url is not None:
            updates[EnvKey.CLIENT_URL] = migration.client_url
        if migration.raw_profiles:
            updates[EnvKey.COMPOSE_PROFILES] = migration.raw_profiles
        updates.update(migration.values)
        quotes.update(migration.quotes)

    project.root.mkdir(parents=True, exist_ok=True)
    project.compose_path.write_text(compose_template(), encoding="utf-8")
    # Create .env owner-only before any secret is written to it.
    project.env_path.touch(mode=0o600, exist_ok=True)
    project.env_path.chmod(0o600)
    env_text = update_env_text(env_template(), updates, quotes)
    project.env_path.write_text(env_text, encoding="utf-8")
    for directory in plan.directories_to_create:
        directory.mkdir(parents=True, exist_ok=True)
    if migration is not None:
        for source_file, relative in migration.config_files:
            target = project.root / CONFIG_DIR / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, target)
        if migration.compose_override is not None:
            (project.root / COMPOSE_OVERRIDE).write_text(
                migration.compose_override, encoding="utf-8"
            )
        for path in plan.files_to_remove:
            path.unlink(missing_ok=True)

    return InitResult(
        directory=project.root,
        compose_path=project.compose_path,
        env_path=project.env_path,
        data_dirs=tuple(
            path.relative_to(project.root).as_posix() for path in plan.directories_to_create
        ),
        env_name=plan.env_name,
        backend=plan.backend,
        ui_port=plan.ui_port,
        qdash_version=plan.qdash_version,
        profiles=plan.profiles,
        admin_username=plan.admin_username,
        admin_password=updates[EnvKey.QDASH_ADMIN_PASSWORD],
        admin_password_stored_in=project.env_path,
        busy_default_port=plan.busy_default_port,
        preserved_keys=plan.preserved_keys,
        warnings=plan.warnings,
        source=plan.source,
        linked_paths=plan.linked_paths,
        config_files=plan.config_files,
        compose_override_path=(
            project.root / COMPOSE_OVERRIDE
            if migration is not None and migration.compose_override is not None
            else None
        ),
    )
