"""``qdash server init``: scaffold the home and settings file of a managed instance.

The command writes what ``qdash server start`` reads and nothing it generates itself: the override directory ``<home>/config.d`` with its ``plugins/`` directory, a short
``<home>/.env`` (``0600``), which ``qdash server start`` and ``qdash server config``
read without ``--env-file``, with the core settings and commented examples, and, for the ``qubex``
backend, a commented ``config.d/plugins/qubex.yaml``. It starts no service, downloads nothing,
and never writes a password; the first ``qdash server start`` generates the credentials.

An existing file is kept unless ``--force``, so running the command again is safe. The result
passes ``qdash server config validate`` without errors or warnings.
"""

from __future__ import annotations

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


def _check_outside_sdk_config(home: Path, env_file: Path, environ: Mapping[str, str]) -> None:
    """Refuse server files in or linked into the SDK's ``$XDG_CONFIG_HOME/qdash``."""
    from qdash.common.config.loader import PLUGIN_OVERRIDE_DIR
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.paths import sdk_config_conflicts, sdk_config_dir

    problems = sdk_config_conflicts(home, environ)
    if problems:
        raise InitError(problems[0])
    sdk_dir = sdk_config_dir(environ)
    override_dir = InstanceLayout(home).config_override_dir
    for flag, path in (
        ("--env-file", env_file),
        (f"{home}/config.d", override_dir.resolve()),
        (f"{home}/config.d/{PLUGIN_OVERRIDE_DIR}", (override_dir / PLUGIN_OVERRIDE_DIR).resolve()),
    ):
        if path.is_relative_to(sdk_dir):
            msg = (
                f"{flag} resolves to {path}, inside {sdk_dir}, the directory of the QDash SDK's "
                "config.toml; keep server files elsewhere, such as the default "
                "~/.local/share/qdash"
            )
            raise InitError(msg)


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
    try:
        _check_outside_sdk_config(home, env_file, environ)
    except RuntimeError as exc:  # XDG_CONFIG_HOME names an unknown ~user
        msg = f"XDG_CONFIG_HOME cannot be expanded: {exc}"
        raise InitError(msg) from exc
    except OSError as exc:  # such as a symbolic link loop under the home
        msg = f"{home} cannot be resolved: {exc}"
        raise InitError(msg) from exc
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

# Qubex configuration tree (chip directories) of the qubex backend.
{config_line}

# Model credentials: with one of them, `qdash server start` runs the Agent Runtime for agent chat
# and the other AI features. --no-agent leaves it out.
# OPENAI_API_KEY=
# ANTHROPIC_API_KEY=
# GEMINI_API_KEY=

# External Agent Runtime, such as the agent-runtime container, instead of the managed one. Set
# both; the token file holds the runtime's credential.
# PI_AGENT_RUNTIME_URL=http://127.0.0.1:8002
# AGENT_RUNTIME_TOKEN_FILE=/path/to/agent-runtime-token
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


def scaffold(
    settings: InitSettings, *, force: bool, environ: Mapping[str, str] | None = None
) -> InitResult:
    """Create the directories and write the files of ``settings``."""
    from qdash.common.config.loader import PLUGIN_OVERRIDE_DIR
    from qdash.runtime.instance import InstanceLayout

    result = InitResult()
    override_dir = InstanceLayout(settings.home).config_override_dir
    for directory in (settings.home, override_dir, override_dir / PLUGIN_OVERRIDE_DIR):
        if directory.is_dir():
            result.existing.append(directory)
        else:
            directory.mkdir(parents=True)
            result.created.append(directory)
    text = render_env_file(settings, os.environ if environ is None else environ)
    _write(settings.env_file, text, force=force, result=result, mode=0o600)
    if settings.backend == QUBEX_BACKEND:
        qubex = override_dir / PLUGIN_OVERRIDE_DIR / f"{QUBEX_BACKEND}.yaml"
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
    out.write("\nNext:\n")
    for command in next_commands(settings, env):
        out.write(f"  {command}\n")
    return EXIT_OK
