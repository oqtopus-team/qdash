"""``qdash server init``: scaffold the home and settings file of a managed instance.

The command writes what ``qdash server start`` reads and nothing it generates itself: the override
directory ``<home>/config.d`` with the directories of ``SCAFFOLD_OVERRIDE_SUBDIRS``, a short
``<home>/.env`` (``0600``), which ``qdash server start`` and ``qdash server config``
read without ``--env-file``, with the core settings and commented examples, and, for the ``qubex``
backend, a commented ``config.d/plugins/qubex.yaml`` and the default Qubex configuration
directory. It starts no service, downloads nothing, and never writes a password; the first
``qdash server start`` generates the credentials.

An existing file is kept unless ``--force``, so running the command again is safe. The result
passes ``qdash server config validate`` without errors or warnings.
"""

from __future__ import annotations

import contextlib
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TextIO
from urllib.parse import urlsplit

from qdash.runtime.env_file import INSTANCE_ENV_FILE_NAME as ENV_FILE_NAME

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2

DEFAULT_PORT = 5714
DEFAULT_BACKEND = "qubex_emulator"
DEFAULT_ENV = "local"
QUBEX_BACKEND = "qubex"
"""The backend whose workflow settings ``config.d/plugins/qubex.yaml`` holds."""

_PLUGINS_SUBDIR = "plugins"
_APP_SUBDIR = "app"
_TOPOLOGIES_SUBDIR = "domain/topologies"
_AGENT_SUBDIR = "agent"
LEGACY_AGENT_SUBDIR = "copilot"
"""Copies of constants of ``qdash.common.config``, whose import would slow ``qdash server list``."""

SCAFFOLD_OVERRIDE_SUBDIRS = (_PLUGINS_SUBDIR, _APP_SUBDIR, _TOPOLOGIES_SUBDIR, _AGENT_SUBDIR)
"""The directories created in ``<home>/config.d``, one per kind of override users add files to.

``tests/infra/test_runtime_config_scaffold_parity.py`` checks them against ``config/`` and
``qdash.common.config``.
"""

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_UNQUOTABLE = ('"', "\\", "$", "\n", "\r", "`")
"""Characters a dotenv value cannot carry here: ``qdash.runtime.env_file`` expands ``$``."""


class InitError(ValueError):
    """An option of ``qdash server init`` that cannot be used; the message is for the user."""


@dataclass(frozen=True)
class InitOptions:
    """The options of ``qdash server init``; None takes the default, or asks for it."""

    home: str | None = None
    env_file: str | None = None
    port: str | None = None
    backend: str | None = None
    env: str | None = None
    client_url: str | None = None
    force: bool = False
    interactive: bool = False
    instance_name: str | None = None
    """The name that selected ``home``, for the commands to run next."""


@dataclass(frozen=True)
class InitSettings:
    """The resolved values the files are written from."""

    home: Path
    env_file: Path
    port: int
    backend: str
    env: str
    client_url: str | None
    qubex_config_path: Path | None = None
    instance_name: str | None = None


@dataclass
class InitResult:
    """What the command wrote and kept, for the report."""

    created: list[Path] = field(default_factory=list)
    overwritten: list[Path] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)
    """Files kept because they exist; ``--force`` replaces them."""
    existing: list[Path] = field(default_factory=list)
    """Directories that already exist."""


def _absolute(flag: str, value: str, cwd: Path, *, keep_name: bool = False) -> Path:
    """``value`` as an absolute path; raise :class:`InitError` for one that cannot be.

    With ``keep_name``, only the parent directory is resolved and the last component is kept as
    given, so a file that is a symbolic link is seen as the link, never as its target.
    """
    if any(character in value for character in "\n\r\0"):
        msg = f"{flag} must not contain line breaks or NUL characters"
        raise InitError(msg)
    try:
        path = Path(value.strip()).expanduser()
        path = path if path.is_absolute() else cwd / path
        if not keep_name:
            return path.resolve()
        if path.name in ("", ".", ".."):
            msg = f"{flag} {value!r} names a directory, not a file"
            raise InitError(msg)
        return path.parent.resolve() / path.name
    except RuntimeError as exc:  # an unknown ~user, or no home directory to expand ~ against
        msg = f"{flag} {value!r} cannot be expanded: {exc}"
        raise InitError(msg) from exc
    except (OSError, ValueError) as exc:  # such as a symbolic link loop
        msg = f"{flag} {value!r} cannot be resolved: {exc}"
        raise InitError(msg) from exc


_MAX_PORT_DIGITS = 5


def parse_port(raw: str) -> int:
    """``raw`` as a port between 1 and 65535; raise :class:`InitError` otherwise."""
    text = raw.strip()
    valid = (
        text.isascii()
        and text.isdecimal()
        and len(text) <= _MAX_PORT_DIGITS
        and 0 < int(text) < 65536
    )
    if not valid:
        shown = raw if len(raw) <= 20 else f"{raw[:20]}..."
        msg = f"--port must be a port between 1 and 65535, not {shown!r}"
        raise InitError(msg)
    return int(text)


def parse_name(flag: str, raw: str) -> str:
    """``raw`` as a backend or environment name: a letter, then letters, digits, _ or -."""
    text = raw.strip()
    if not _NAME.match(text):
        msg = f"{flag} must start with a letter and hold only letters, digits, _ and -"
        raise InitError(msg)
    return text


def parse_client_url(raw: str) -> str | None:
    """``raw`` as ``CLIENT_URL``: blank is None, else an http(s) URL with a host and no credentials."""
    from qdash.common.capabilities import is_valid_host

    text = raw.strip().rstrip("/")
    if not text:
        return None
    flag = "--client-url"
    if any(character.isspace() for character in text):
        msg = f"{flag} must not contain spaces or line breaks"
        raise InitError(msg)
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        msg = f"{flag} is not a valid URL (check the host and the port)"
        raise InitError(msg) from exc
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        msg = f"{flag} must be an http:// or https:// URL with a host"
        raise InitError(msg)
    if not is_valid_host(host):
        msg = f"{flag} names an invalid host"
        raise InitError(msg)
    if port == 0:
        msg = f"{flag} names port 0"
        raise InitError(msg)
    if parts.username is not None or parts.password is not None:
        msg = f"{flag} must not hold credentials"
        raise InitError(msg)
    _check_quotable(flag, text)
    return text


def _check_quotable(flag: str, value: str) -> None:
    if any(character in value for character in _UNQUOTABLE):
        msg = f"{flag} must not contain quotes, backslashes, $, backticks, or line breaks"
        raise InitError(msg)


def _agent_override_dir(home: Path) -> Path:
    """``config.d/agent``, or the legacy ``config.d/copilot`` when only that exists.

    Creating an empty ``agent/`` beside it would stop the overrides in ``copilot/`` from being
    read (``qdash.common.config.agent_profile.default_agent_config_dir``).
    """
    from qdash.runtime.instance import InstanceLayout

    override_dir = InstanceLayout(home).config_override_dir
    agent_dir = override_dir / _AGENT_SUBDIR
    legacy_dir = override_dir / LEGACY_AGENT_SUBDIR
    return legacy_dir if legacy_dir.is_dir() and not agent_dir.exists() else agent_dir


def _override_directories(home: Path) -> list[Path]:
    """``config.d`` and the directories to create in it."""
    from qdash.runtime.instance import InstanceLayout

    override_dir = InstanceLayout(home).config_override_dir
    return [
        override_dir,
        *(
            _agent_override_dir(home) if subdir == _AGENT_SUBDIR else override_dir / subdir
            for subdir in SCAFFOLD_OVERRIDE_SUBDIRS
        ),
    ]


def _scaffold_directories(settings: InitSettings) -> list[Path]:
    """Every directory :func:`scaffold` creates, parents first."""
    from qdash.runtime.instance import InstanceLayout

    directories = [settings.home, *_override_directories(settings.home)]
    tree = InstanceLayout(settings.home).qubex_config_dir
    if settings.backend == QUBEX_BACKEND and settings.qubex_config_path in (None, tree):
        directories.append(tree)
    return directories


def _check_outside_sdk_config(
    home: Path,
    env_file: Path,
    directories: list[Path],
    environ: Mapping[str, str],
    qubex_config_path: Path | None = None,
) -> None:
    """Refuse server files in or linked into the SDK's ``$XDG_CONFIG_HOME/qdash``.

    Each of ``directories`` is checked with its parents below ``home``, any of which may be a link.
    ``qubex_config_path`` is not created, but the server writes calibration data to it.
    """
    from qdash.runtime.paths import sdk_config_conflicts, sdk_config_dir

    try:
        problems = sdk_config_conflicts(home, environ)
        sdk_dir = sdk_config_dir(environ)
    except RuntimeError as exc:  # XDG_CONFIG_HOME names an unknown ~user
        msg = f"XDG_CONFIG_HOME cannot be expanded: {exc}"
        raise InitError(msg) from exc
    if problems:
        raise InitError(problems[0])
    places = {
        path: None
        for directory in directories
        for path in reversed((directory, *directory.parents))
        if path != home and path.is_relative_to(home)
    }
    try:
        resolved = [("--env-file", env_file), *((str(path), path.resolve()) for path in places)]
        if qubex_config_path is not None:
            resolved.append(("QUBEX_CONFIG_PATH", qubex_config_path.resolve()))
    except (OSError, RuntimeError) as exc:  # such as a symbolic link loop under the home
        msg = f"{home} cannot be resolved: {exc}"
        raise InitError(msg) from exc
    for flag, path in resolved:
        if path.is_relative_to(sdk_dir):
            msg = (
                f"{flag} resolves to {path}, inside {sdk_dir}, the directory of the QDash SDK's "
                "config.toml; keep server files elsewhere, such as the default "
                "~/.local/share/qdash"
            )
            raise InitError(msg)


def check_scaffold(settings: InitSettings, environ: Mapping[str, str] | None = None) -> None:
    """Raise :class:`InitError` when :func:`scaffold` or the server would write into the SDK's directory."""
    _check_outside_sdk_config(
        settings.home,
        settings.env_file,
        _scaffold_directories(settings),
        os.environ if environ is None else environ,
        settings.qubex_config_path,
    )


def _check_env_file_place(home: Path, env_file: Path) -> None:
    """Refuse a settings file where it would replace a directory or be read as an override."""
    from qdash.runtime.instance import InstanceLayout

    override_dir = InstanceLayout(home).config_override_dir.resolve()
    if env_file == home:
        msg = f"--env-file {env_file} is the instance home"
        raise InitError(msg)
    if env_file.is_relative_to(override_dir):
        msg = (
            f"--env-file {env_file} is inside the override directory {override_dir}, whose "
            "files QDash reads as configuration; keep it elsewhere, such as the home"
        )
        raise InitError(msg)
    if env_file.is_dir():
        msg = f"--env-file {env_file} is a directory"
        raise InitError(msg)


def resolve_settings(
    options: InitOptions,
    environ: Mapping[str, str],
    cwd: Path,
    ask: Callable[[str, str], str] | None = None,
) -> InitSettings:
    """The values to write; ``ask(question, default)`` prompts for those not given.

    Raises :class:`InitError` for a value that cannot be used.
    """
    from qdash.runtime.paths import qdash_home

    def value(given: str | None, question: str, default: str) -> str:
        if given is not None:
            return given
        if ask is None:
            return default
        return ask(question, default).strip() or default

    if options.home is not None:
        given_home = options.home
    else:
        # Only without --home: an unusable inherited QDASH_HOME must not stop an explicit one.
        try:
            default_home = str(qdash_home(dict(environ)))
        except RuntimeError as exc:
            msg = f"QDASH_HOME or XDG_DATA_HOME cannot be expanded: {exc}; pass --home"
            raise InitError(msg) from exc
        given_home = value(None, "Instance home", default_home)
    home = _absolute("--home", given_home, cwd)
    backend = parse_name("--backend", value(options.backend, "Default backend", DEFAULT_BACKEND))
    port = parse_port(value(options.port, "Port browsers open", str(DEFAULT_PORT)))
    if options.client_url is not None:
        client_url = parse_client_url(options.client_url)
    elif ask is not None:
        client_url = parse_client_url(ask("Public URL (CLIENT_URL; empty for none)", ""))
    else:
        client_url = None
    env = parse_name("--env", options.env if options.env is not None else DEFAULT_ENV)
    env_file = (
        _absolute("--env-file", options.env_file, cwd, keep_name=True)
        if options.env_file is not None
        else home / ENV_FILE_NAME
    )
    _check_quotable("--home", str(home))
    _check_outside_sdk_config(home, env_file, _override_directories(home), environ)
    _check_env_file_place(home, env_file)
    return InitSettings(
        home, env_file, port, backend, env, client_url, instance_name=options.instance_name
    )


def render_env_file(settings: InitSettings, environ: Mapping[str, str]) -> str:
    """The text of the settings file: the core settings, then commented examples."""
    client_url = (
        f'CLIENT_URL="{settings.client_url}"'
        if settings.client_url is not None
        else "# CLIENT_URL=https://qdash.example.com"
    )
    config_line = "# QUBEX_CONFIG_PATH=/path/to/qubex-config"
    if settings.qubex_config_path is not None:
        _check_quotable("QUBEX_CONFIG_PATH", str(settings.qubex_config_path))
        config_line = f'QUBEX_CONFIG_PATH="{settings.qubex_config_path}"'
    options = command_options(settings, environ)
    start = f"qdash server start {options}" if options else "qdash server start"
    return f"""\
# QDash instance settings, written by `qdash server init`. Read them with
#   {start}
# Variables set in the shell win over this file. Check it with `qdash server config validate`.

# Instance home: data, logs, run state, and the overrides in config.d/.
QDASH_HOME="{settings.home}"
ENV="{settings.env}"
DEFAULT_BACKEND="{settings.backend}"
# The one port browsers open: the web UI, /api, /prefect, and /mcp.
QDASH_PORT={settings.port}
# Browser-facing URL, when a reverse proxy or tunnel serves QDash at another address.
{client_url}
# DEFAULT_THEME=light

# Application settings, such as settings.yaml and workflow.yaml: a file in config.d/{_APP_SUBDIR}/
# replaces only the keys it sets.

# Qubex configuration tree (chip directories) of the qubex backend.
{config_line}
# Qubex Experiment configuration mode; unset uses the qubex default.
# QUBEX_CONFIGURATION_MODE=ge-ef-cr
# Directories of custom calibration tasks, separated by ":".
# CALIB_TASKS_EXTRA_PATHS=/path/to/calibtasks

# Custom chip topologies: add <topology_id>.yaml files to config.d/{_TOPOLOGIES_SUBDIR}/.

# AI Agent. With a model credential or endpoint, `qdash server start` runs the Agent Runtime for
# agent chat and the other AI features; --no-agent leaves it out. Override the Agent's models and
# settings with chat.yaml, config.yaml, and profiles/ in config.d/{_AGENT_SUBDIR}/.
# OPENAI_API_KEY=
# ANTHROPIC_API_KEY=
# GEMINI_API_KEY=
# Deployment profile, a directory in agent/profiles/.
# QDASH_AGENT_PROFILE=oqtopus
# OpenAI-compatible endpoint (the base URL includes /v1). Duplicate the pair with any suffix and
# use the same names in the Agent's YAML files.
# OPENAI_COMPATIBLE_BASE_URL_CHAT=
# OPENAI_COMPATIBLE_API_KEY_CHAT=
# Classifier; off until both are set.
# CLASSIFIER_BASE_URL=
# CLASSIFIER_API_KEY=
# Cloudflare Access service token for the endpoints above: set both or neither.
# CF_ACCESS_CLIENT_ID=
# CF_ACCESS_CLIENT_SECRET=
# Bedrock
# AWS_REGION=
# AWS_BASE_URL=
# AWS_BEARER_TOKEN_BEDROCK=
# External Agent Runtime, such as the agent-runtime container, instead of the managed one. Set
# both; the token file holds the runtime's credential.
# PI_AGENT_RUNTIME_URL=http://127.0.0.1:8002
# AGENT_RUNTIME_TOKEN_FILE=/path/to/agent-runtime-token

# Slack notifications, with the qdash-slack plugin: a webhook URL, or a bot token with a channel.
# QDASH_SLACK_WEBHOOK_URL=
# QDASH_SLACK_BOT_TOKEN=
# QDASH_SLACK_CHANNEL_ID=
# QDASH_SLACK_AGENT_CHANNEL_ID=
# QDASH_SLACK_EVENTS=task.failed,parameters.updated,forum.post.created,forum.reply.created,forum.status.changed,agent.intervention,agent.session

# Tuning. The values shown are the defaults, except for the memory limit.
# Log a warning for an API request slower than this many milliseconds; 0 turns it off.
# QDASH_SLOW_REQUEST_MS=500
# Most worker processes one parallel calibration step starts.
# QDASH_MAX_PARALLEL_WORKERS=16
# Save Plotly figures as JSON only, without the PNG export.
# QDASH_SKIP_FIGURE_PNG_EXPORT=false
# Memory limit of each parallel worker process; unset keeps Dask's default.
# QDASH_DASK_WORKER_MEMORY_LIMIT=2GiB
# MongoDB connections, and BLAS and OpenMP threads, of each worker process.
# QDASH_MONGO_MAX_POOL_SIZE=10
# OMP_NUM_THREADS=1
# OPENBLAS_NUM_THREADS=1
# MKL_NUM_THREADS=1
# NUMEXPR_NUM_THREADS=1

# Integrations
# Qubex configuration repository for the Config page's pull and pull-request actions.
# CONFIG_REPO_URL=
# GITHUB_TOKEN=
# GITHUB_USER=
# Task knowledge repository.
# KNOWLEDGE_REPO_URL=
"""


QUBEX_OVERRIDE = """\
# Site settings of the qubex plugin, merged over the bundled configuration.
# Uncomment and edit; `qdash server config validate` rejects a misspelled setting.
# The settings are seed_import, params_updater, and github; for example, to push the
# configuration repository to the lab branch:
# config:
#   github:
#     branch: lab
"""


def _write(path: Path, text: str, *, force: bool, result: InitResult, mode: int = 0o644) -> None:
    """Write ``path`` unless it exists; with ``force``, replace it atomically.

    Without ``force`` the file is created exclusively, so an existing file, or one that appears
    meanwhile, is never touched. With ``force`` the text goes to a new, exclusively created
    temporary file beside it, which then replaces ``path``.
    """
    import tempfile

    data = text.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not force:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        except FileExistsError:
            result.skipped.append(path)
            return
        try:
            _write_all(descriptor, data, mode)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        result.created.append(path)
        return
    existed = path.exists() or path.is_symlink()
    descriptor, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        _write_all(descriptor, data, mode)
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    (result.overwritten if existed else result.created).append(path)


def _write_all(descriptor: int, data: bytes, mode: int) -> None:
    """Write ``data`` to ``descriptor``, set ``mode`` despite the umask, and close it."""
    try:
        if os.name == "posix":
            os.fchmod(descriptor, mode)
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view) :]
    finally:
        os.close(descriptor)


def _effective_qubex_config(settings: InitSettings, environ: Mapping[str, str]) -> str | None:
    """The Qubex configuration tree the server reads; None when its backend is another one.

    The shell wins over the settings file, which may be an edited one that was kept, and both
    win over ``settings``.
    """
    from qdash.runtime.env_file import EnvFileError, load_env_file
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.paths import CONFIG_TREE_ENVS, select_config_tree

    effective = dict(environ)
    # An unreadable file is for `qdash server config validate` to report.
    with contextlib.suppress(EnvFileError):
        load_env_file(str(settings.env_file), effective, strict=True)
    backend = effective.get("DEFAULT_BACKEND", "").strip() or settings.backend
    if backend != QUBEX_BACKEND:
        return None
    try:
        selected = select_config_tree(effective)
        if selected is not None:
            return str(Path(selected[1]).expanduser())
    except RuntimeError:  # an unknown ~user, also for `qdash server config validate` to report
        return next(
            value for name in CONFIG_TREE_ENVS if (value := effective.get(name, "").strip())
        )
    return str(settings.qubex_config_path or InstanceLayout(settings.home).config_tree_dir)


def config_summary(settings: InitSettings, environ: Mapping[str, str] | None = None) -> str:
    """Where the configuration of ``settings`` lives, one aligned ``label: path`` per line."""
    from qdash.runtime.instance import InstanceLayout

    override_dir = InstanceLayout(settings.home).config_override_dir
    rows = [("Settings", str(settings.env_file))]
    tree = _effective_qubex_config(settings, os.environ if environ is None else environ)
    if tree is not None:
        rows.append(("Qubex config", tree))
    agent = _agent_override_dir(settings.home)
    rows += [
        ("App config", str(override_dir / _APP_SUBDIR)),
        ("Topologies", str(override_dir / _TOPOLOGIES_SUBDIR)),
        ("Agent config", f"{agent} (API keys in {settings.env_file.name})"),
    ]
    return "".join(f"{label + ':':<13} {value}\n" for label, value in rows)


def scaffold(
    settings: InitSettings, *, force: bool, environ: Mapping[str, str] | None = None
) -> InitResult:
    """Create the directories and write the files of ``settings``.

    Raises :class:`InitError`, before anything is created, for a directory linked into the SDK's.
    """
    from qdash.runtime.instance import InstanceLayout

    check_scaffold(settings, environ)
    result = InitResult()
    for directory in _scaffold_directories(settings):
        if directory.is_dir():
            result.existing.append(directory)
        else:
            directory.mkdir(parents=True)
            result.created.append(directory)
    text = render_env_file(settings, os.environ if environ is None else environ)
    _write(settings.env_file, text, force=force, result=result, mode=0o600)
    if settings.backend == QUBEX_BACKEND:
        override_dir = InstanceLayout(settings.home).config_override_dir
        qubex = override_dir / _PLUGINS_SUBDIR / f"{QUBEX_BACKEND}.yaml"
        _write(qubex, QUBEX_OVERRIDE, force=force, result=result)
    return result


def _quote(path: Path) -> str:
    import shlex

    return shlex.quote(str(path))


def command_options(settings: InitSettings, environ: Mapping[str, str]) -> str:
    """The options that make ``qdash server start`` use ``settings``; empty when none are needed.

    ``--name`` for a named instance; otherwise ``--home`` only when the home is not the one resolved without it (``QDASH_HOME``, else the
    default), and ``--env-file`` only when the file is not ``<home>/.env``, which is read
    by default.
    """
    from qdash.runtime.named_instances import named_home
    from qdash.runtime.paths import qdash_home

    options: list[str] = []
    try:
        default_home: Path | None = qdash_home(dict(environ))
    except RuntimeError:
        default_home = None
    if settings.instance_name is not None and settings.home == named_home(settings.instance_name):
        options.append(f"--name {settings.instance_name}")
    elif settings.home != default_home:
        options.append(f"--home {_quote(settings.home)}")
    if settings.env_file != settings.home / ENV_FILE_NAME:
        options.append(f"--env-file {_quote(settings.env_file)}")
    return " ".join(options)


def next_commands(settings: InitSettings, environ: Mapping[str, str] | None = None) -> list[str]:
    """The commands to run after ``init``."""
    env = os.environ if environ is None else environ
    options = command_options(settings, env)
    suffix = f" {options}" if options else ""
    return [f"qdash server config validate{suffix}", f"qdash server start{suffix}"]


def _prompt(stdin: TextIO, stdout: TextIO) -> Callable[[str, str], str]:
    def ask(question: str, default: str) -> str:
        stdout.write(f"{question} [{default}]: " if default else f"{question}: ")
        stdout.flush()
        line = stdin.readline()
        if not line:
            raise EOFError
        return line.rstrip("\n")

    return ask


def run_init(
    options: InitOptions,
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """``qdash server init``: 0 on success, 1 when a file cannot be written, 2 for an option."""
    env = os.environ if environ is None else environ
    base = Path.cwd() if cwd is None else cwd
    source = sys.stdin if stdin is None else stdin
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    ask = _prompt(source, out) if options.interactive else None
    try:
        settings = resolve_settings(options, env, base, ask)
    except InitError as exc:
        err.write(f"qdash: error: {exc}\n")
        return EXIT_USAGE
    except (EOFError, KeyboardInterrupt):
        err.write("\nqdash: error: no answer; nothing was written\n")
        return EXIT_USAGE
    try:
        result = scaffold(settings, force=options.force, environ=env)
    except InitError as exc:
        err.write(f"qdash: error: {exc}\n")
        return EXIT_USAGE
    except OSError as exc:
        err.write(f"qdash: error: cannot write the instance files: {exc}\n")
        return EXIT_FAILURE
    for label, paths in (
        ("created", result.created),
        ("overwritten", result.overwritten),
        ("exists", result.existing),
        ("kept", result.skipped),
    ):
        for path in paths:
            out.write(f"  {label:<11} {path}\n")
    if result.skipped:
        out.write("Existing files were kept; pass --force to replace them.\n")
    out.write(f"\n{config_summary(settings, env)}")
    out.write("\nNext:\n")
    for command in next_commands(settings, env):
        out.write(f"  {command}\n")
    return EXIT_OK
