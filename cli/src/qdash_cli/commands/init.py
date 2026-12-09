"""``qdash init``: write ``compose.yaml`` and a ``.env`` with generated secrets."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from qdash_cli.compose_ls import list_compose_projects, name_conflict
from qdash_cli.context import CliError
from qdash_cli.env import generate_secret, parse_port, update_env_text
from qdash_cli.project import (
    DEFAULT_ENV_NAME,
    DEFAULT_UI_PORT,
    Project,
    sanitize_env_name,
    validate_env_name,
)
from qdash_cli.templates import compose_template, env_template

if TYPE_CHECKING:
    import argparse

    from qdash_cli.context import CliContext

BACKENDS = ("fake", "qubex")
PROFILES = ("agent", "tunnel")
DATA_DIRS = ("mongo_data/data/db", "postgres_data", "calib_data", "qubex-config")
LOCAL_ENV_NAME = "qdash-local"
PORT_SCAN = 100


@dataclass
class InitSettings:
    """The values ``init`` writes into ``.env``."""

    env_name: str = DEFAULT_ENV_NAME
    backend: str = "qubex"
    port: int = DEFAULT_UI_PORT
    client_url: str | None = None
    qdash_version: str = "latest"
    admin_username: str = "admin"
    profiles: list[str] = field(default_factory=list)
    # Set when the default port was busy and init picked the next free one.
    busy_default_port: bool = False


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the ``init`` subcommand."""
    parser = subparsers.add_parser(
        "init",
        help="create compose.yaml and .env for a new installation",
        description="Create compose.yaml and .env with generated passwords in DIR.",
    )
    parser.add_argument("dir", nargs="?", default=".", help="installation directory (default: .)")
    parser.add_argument(
        "--local",
        action="store_true",
        help="non-interactive quickstart: fake backend, generated secrets",
    )
    parser.add_argument(
        "--name",
        "--env",
        dest="name",
        help="Compose project name (ENV); unique per host (default: from DIR)",
    )
    parser.add_argument("-y", "--yes", action="store_true", help="accept defaults without asking")
    parser.add_argument(
        "--backend", choices=BACKENDS, help="qubex for hardware, fake for the virtual device"
    )
    parser.add_argument(
        "--port", type=int, help=f"published UI port (default: first free from {DEFAULT_UI_PORT})"
    )
    parser.add_argument(
        "--client-url", help="browser-facing URL (default: http://localhost:${UI_PORT})"
    )
    parser.add_argument("--qdash-version", help="image tag of the qdash-* images (default: latest)")
    parser.add_argument(
        "--profile",
        action="append",
        choices=PROFILES,
        default=[],
        help="enable an optional Compose profile; repeatable",
    )
    parser.add_argument("--force", action="store_true", help="overwrite compose.yaml and .env")


def default_env_name(directory: str, *, local: bool) -> str:
    """Return the Compose project name for an installation in ``directory``.

    An explicit directory names the project after itself, so two installations in
    different directories get different names without any flag.
    """
    fallback = LOCAL_ENV_NAME if local else DEFAULT_ENV_NAME
    if directory == ".":
        return fallback
    return sanitize_env_name(Path(directory).expanduser().resolve().name) or fallback


def first_free_port(ctx: CliContext, start: int = DEFAULT_UI_PORT) -> int | None:
    """Return the first port from ``start`` that nothing listens on, or None."""
    for port in range(start, min(start + PORT_SCAN, 65536)):
        if not ctx.port_in_use(port):
            return port
    return None


def _resolve_settings(args: argparse.Namespace, ctx: CliContext) -> InitSettings:
    settings = InitSettings()
    if args.local:
        settings.backend = "fake"
    if args.name is not None:
        if not validate_env_name(args.name):
            raise CliError(
                f"invalid --name {args.name!r}; use lowercase letters, digits, '-' and '_', "
                "starting with a letter or digit"
            )
        settings.env_name = args.name
    else:
        settings.env_name = default_env_name(args.dir, local=args.local)
    if args.backend is not None:
        settings.backend = args.backend
    if args.port is not None:
        settings.port = args.port
    else:
        free = first_free_port(ctx)
        if free is None:
            ctx.err(
                f"warning: ports {DEFAULT_UI_PORT}-{DEFAULT_UI_PORT + PORT_SCAN - 1} are all "
                f"in use; using {DEFAULT_UI_PORT}"
            )
        else:
            settings.port = free
            settings.busy_default_port = free != DEFAULT_UI_PORT
    settings.client_url = args.client_url
    if args.qdash_version is not None:
        settings.qdash_version = args.qdash_version
    settings.profiles = sorted(set(args.profile))
    if ctx.is_tty and not args.local and not args.yes:
        _ask(ctx, settings)
    if parse_port(str(settings.port)) is None:
        raise CliError(f"invalid port {settings.port}; use 1-65535")
    if args.port is not None and ctx.port_in_use(settings.port):
        ctx.err(f"warning: port {settings.port} is in use now; `qdash up` fails until it is free")
    return settings


def _ask(ctx: CliContext, settings: InitSettings) -> None:
    while True:
        name = ctx.prompt("Compose project name (ENV, unique per host)", settings.env_name)
        if validate_env_name(name):
            settings.env_name = name
            break
        ctx.err("use lowercase letters, digits, '-' and '_', starting with a letter or digit")
    while True:
        backend = ctx.prompt(f"Backend ({'/'.join(BACKENDS)})", settings.backend)
        if backend in BACKENDS:
            settings.backend = backend
            break
        ctx.err(f"choose one of: {', '.join(BACKENDS)}")
    while True:
        port = parse_port(ctx.prompt("UI port", str(settings.port)))
        if port is not None:
            settings.port = port
            break
        ctx.err("enter a port between 1 and 65535")
    client_url = ctx.prompt(
        "Browser-facing URL", settings.client_url or "http://localhost:${UI_PORT}"
    )
    settings.client_url = None if client_url == "http://localhost:${UI_PORT}" else client_url
    settings.qdash_version = ctx.prompt("QDash image tag", settings.qdash_version)
    settings.admin_username = ctx.prompt("Administrator username", settings.admin_username)
    while True:
        answer = ctx.prompt(
            f"Optional profiles, comma-separated ({'/'.join(PROFILES)})",
            ",".join(settings.profiles),
        )
        chosen = sorted({name.strip() for name in answer.split(",") if name.strip()})
        unknown = [name for name in chosen if name not in PROFILES]
        if not unknown:
            settings.profiles = chosen
            break
        ctx.err(f"unknown profile: {', '.join(unknown)}")


def run(args: argparse.Namespace, ctx: CliContext) -> int:
    """Create the installation files."""
    project = Project.at(args.dir)
    existing = [p.name for p in (project.compose_path, project.env_path) if p.exists()]
    if existing and not args.force:
        raise CliError(
            f"{', '.join(existing)} already exists in {project.root}; pass --force to overwrite"
        )
    settings = _resolve_settings(args, ctx)
    _check_name_is_free(ctx, project, settings.env_name)
    admin_password = generate_secret()
    updates = {
        "QDASH_VERSION": settings.qdash_version,
        "ENV": settings.env_name,
        "DEFAULT_BACKEND": settings.backend,
        "UI_PORT": str(settings.port),
        "QDASH_ADMIN_USERNAME": settings.admin_username,
        "QDASH_ADMIN_PASSWORD": admin_password,
        "MONGO_INITDB_ROOT_PASSWORD": generate_secret(),
        "POSTGRES_PASSWORD": generate_secret(),
    }
    if settings.client_url is not None:
        updates["CLIENT_URL"] = settings.client_url
    if settings.profiles:
        updates["COMPOSE_PROFILES"] = ",".join(settings.profiles)

    project.root.mkdir(parents=True, exist_ok=True)
    project.compose_path.write_text(compose_template(), encoding="utf-8")
    # Create .env owner-only before any secret is written to it.
    project.env_path.touch(mode=0o600, exist_ok=True)
    project.env_path.chmod(0o600)
    project.env_path.write_text(update_env_text(env_template(), updates), encoding="utf-8")
    for name in DATA_DIRS:
        (project.root / name).mkdir(parents=True, exist_ok=True)

    _summary(ctx, project, settings, admin_password)
    return 0


def _check_name_is_free(ctx: CliContext, project: Project, name: str) -> None:
    """Fail when another installation on this host already uses the project name."""
    projects = list_compose_projects(ctx)
    if projects is None:
        return
    other = name_conflict(projects, name, project)
    if other is None:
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


def _summary(
    ctx: CliContext, project: Project, settings: InitSettings, admin_password: str
) -> None:
    ctx.out(f"Created {project.compose_path}")
    ctx.out(f"Created {project.env_path} (mode 600)")
    ctx.out(f"Created data directories: {', '.join(DATA_DIRS)}")
    ctx.out()
    ctx.out(f"Compose project (ENV): {settings.env_name}")
    ctx.out(
        f"Backend: {settings.backend}   UI port: {settings.port}   Image tag: {settings.qdash_version}"
    )
    if settings.busy_default_port:
        ctx.out(f"Port {DEFAULT_UI_PORT} was busy, so UI_PORT is {settings.port}.")
    if settings.profiles:
        ctx.out(f"Profiles: {', '.join(settings.profiles)}")
    ctx.out()
    ctx.out("Administrator account (shown once; it is also stored in .env):")
    ctx.out(f"  username: {settings.admin_username}")
    ctx.out(f"  password: {admin_password}")
    ctx.out()
    if settings.backend == "qubex":
        ctx.out("Put your qubex configuration in qubex-config/ (or set CONFIG_PATH in .env).")
    if "tunnel" in settings.profiles:
        ctx.out("Set TUNNEL_TOKEN in .env for the Cloudflare Tunnel.")
    if "agent" in settings.profiles:
        ctx.out("Set an AI model key or endpoint in .env, such as ANTHROPIC_API_KEY.")
    ctx.out("Next steps:")
    ctx.out(f"  qdash doctor {project.root}")
    ctx.out(f"  qdash up {project.root}")
