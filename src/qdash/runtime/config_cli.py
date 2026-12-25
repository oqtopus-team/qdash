"""``qdash server config view`` and ``qdash server config validate``.

``view`` prints the configuration a server process would run with (:mod:`qdash.runtime.config_view`):
paths, public URLs, MongoDB and Prefect, ports, the default backend, and the worker defaults,
with ``--show-sources`` naming where each value comes from. ``validate`` checks the same
configuration and exits 1 on an error, 0 otherwise:

- Errors: the home or override directory inside the SDK's ``$XDG_CONFIG_HOME/qdash`` or
  holding a ``config.toml``, an invalid port or count, a value :class:`qdash.config.Settings`
  rejects, and an override YAML file that does not parse.
- Warnings, outside a container only: values that belong to Docker Compose, such as
  ``MONGO_HOST=mongo``, a ``prefect-server`` URL, or ``/app/...`` paths that do not exist, and,
  for a managed instance, links that would point at another port than the one serving the UI.

Neither command starts, connects to, or writes anything, and neither prints a secret.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from qdash.runtime.config_view import (
    MODE_MANAGED,
    ConfigInputs,
    ConfigOptions,
    ConfigView,
    resolve_view,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

Level = Literal["error", "warning", "note"]

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_USAGE = 2

COMPOSE_PREFECT_HOST = "prefect-server"
CONTAINER_ROOT = Path("/app")
SDK_CONFIG_FILE = "config.toml"
COMPOSE_PATH_ENVS = (
    "QDASH_CONFIG_DIR",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "QDASH_LOG_DIR",
    "CALIB_DATA_PATH",
    "CONFIG_PATH",
)
"""Directories the Compose files set to container paths under ``/app``."""
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@dataclass(frozen=True)
class Finding:
    """One result of ``validate``."""

    level: Level
    code: str
    message: str


def in_container(root: Path = Path("/")) -> bool:
    """Whether this process runs in a Docker or Podman container."""
    return (root / ".dockerenv").exists() or (root / "run" / ".containerenv").exists()


def _sdk_findings(inputs: ConfigInputs, effective: Mapping[str, str]) -> Iterator[Finding]:
    from qdash.runtime.paths import CONFIG_OVERRIDE_DIR_ENV, HOME_ENV, sdk_config_conflicts

    home = inputs.home if inputs.mode == MODE_MANAGED else None
    for message in sdk_config_conflicts(home, inputs.environ):
        yield Finding("error", "sdk-config-conflict", message)
    override = effective.get(CONFIG_OVERRIDE_DIR_ENV, "").strip()
    for name, directory in (
        (HOME_ENV, home),
        (CONFIG_OVERRIDE_DIR_ENV, Path(override) if override else None),
    ):
        if directory is not None and (directory / SDK_CONFIG_FILE).is_file():
            yield Finding(
                "error",
                "sdk-config-conflict",
                f"{name} {directory} holds {SDK_CONFIG_FILE}, the QDash SDK's client "
                "configuration; keep server files in a directory of their own",
            )


def _is_decimal(text: str) -> bool:
    return text.isascii() and text.isdecimal()


def _number_problem(kind: str, raw: str) -> str | None:
    """What is wrong with ``raw`` as a value of ``kind``, or None; never the value itself."""
    if kind == "port" and not (_is_decimal(raw) and 0 < int(raw) < 65536):
        return "must be a port between 1 and 65535"
    if kind == "positive-int" and not (_is_decimal(raw) and int(raw) >= 1):
        return "must be an integer of at least 1"
    if kind == "int" and not _is_decimal(raw.removeprefix("-")):
        return "must be an integer"
    return None


def _number_findings(
    inputs: ConfigInputs, effective: Mapping[str, str], view: ConfigView
) -> Iterator[Finding]:
    """Invalid numbers, given or set for the services; the value is never repeated.

    The values the user gave are checked as well as the services' environment: a managed
    instance replaces some of them, such as ``API_PORT`` with its default, but
    ``qdash worker start`` and ``--external`` would still read them. A value may hold a
    credential (a URL pasted into the wrong variable), so a finding names only the variable
    and the constraint.
    """
    from qdash.common.env_registry import ENV_REGISTRY

    reported: set[str] = set()
    for spec in ENV_REGISTRY:
        if spec.client_only:
            continue
        values = {inputs.environ.get(spec.name, "").strip(), effective.get(spec.name, "").strip()}
        problems = sorted(
            {
                problem
                for raw in values
                if raw and (problem := _number_problem(spec.kind, raw)) is not None
            }
        )
        if problems:
            reported.add(spec.name)
            yield Finding("error", "invalid-number", f"{spec.name} {problems[0]}")
    # Settings errors carry only the field and pydantic's reason, never the input value.
    for name, reason in view.settings_errors:
        if name not in reported:
            yield Finding("error", "invalid-setting", f"{name}: {reason}")


def _yaml_problem(exc: Exception) -> str:
    """Why a file is not valid YAML, without any of its text.

    PyYAML quotes the offending line in its messages, and even its problem text can quote
    input, such as an undefined alias or an unknown tag, which may be a password. Only a
    fixed message and the position are kept.
    """
    import yaml

    if isinstance(exc, yaml.MarkedYAMLError):
        mark = exc.problem_mark
        if mark is not None:
            return f"invalid YAML at line {mark.line + 1}, column {mark.column + 1}"
        return "invalid YAML"
    if isinstance(exc, yaml.YAMLError):
        return "invalid YAML"
    if isinstance(exc, UnicodeDecodeError):
        return "not UTF-8 text"
    return f"cannot be read ({type(exc).__name__})"


def _yaml_findings(effective: Mapping[str, str]) -> Iterator[Finding]:
    import yaml

    from qdash.common.config.paths import resolve_config_dir, resolve_config_override_dir

    override_dir = resolve_config_override_dir(resolve_config_dir(effective), effective)
    if override_dir is None or not override_dir.is_dir():
        return
    for path in sorted(override_dir.rglob("*")):
        if path.suffix not in {".yaml", ".yml"} or not path.is_file():
            continue
        try:
            yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            yield Finding(
                "error", "override-yaml", f"{path} cannot be read as YAML: {_yaml_problem(exc)}"
            )


def _under_container_root(value: str) -> bool:
    path = Path(value)
    return path == CONTAINER_ROOT or path.is_relative_to(CONTAINER_ROOT)


def _compose_findings(inputs: ConfigInputs, effective: Mapping[str, str]) -> Iterator[Finding]:
    env = inputs.environ
    replaced = (
        "; a managed instance replaces it, but `qdash worker start` and "
        "`qdash server start --external` would use it"
        if inputs.mode == MODE_MANAGED
        else ""
    )
    if env.get("MONGO_HOST", "").strip() == "mongo":
        yield Finding(
            "warning",
            "compose-value",
            "MONGO_HOST=mongo names the Docker Compose service, which does not resolve "
            f"outside Compose{replaced}",
        )
    prefect_url = env.get("PREFECT_API_URL", "").strip()
    if prefect_url and _hostname(prefect_url) == COMPOSE_PREFECT_HOST:
        yield Finding(
            "warning",
            "compose-value",
            f"PREFECT_API_URL points at {COMPOSE_PREFECT_HOST}, the Docker Compose service, "
            f"which does not resolve outside Compose{replaced}",
        )
    for name in COMPOSE_PATH_ENVS:
        value = effective.get(name, "").strip()
        if value and _under_container_root(value) and not Path(value).exists():
            yield _missing_container_path(name, value)
    for raw in effective.get("CALIB_TASKS_EXTRA_PATHS", "").split(os.pathsep):
        entry = raw.strip()
        if entry and _under_container_root(entry) and not Path(entry).exists():
            yield _missing_container_path("CALIB_TASKS_EXTRA_PATHS", entry)
    if inputs.mode == MODE_MANAGED:
        yield from _public_port_findings(env, effective)


def _missing_container_path(name: str, value: str) -> Finding:
    return Finding(
        "warning",
        "compose-value",
        f"{name} names {value}, a Docker Compose container path that does not exist here",
    )


def _hostname(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _public_port_findings(
    env: Mapping[str, str], effective: Mapping[str, str]
) -> Iterator[Finding]:
    """Links built from a Compose ``UI_PORT`` or ``CLIENT_URL`` miss a managed instance's UI."""
    api_port = effective.get("API_PORT", "").strip()
    client_url = env.get("CLIENT_URL", "").strip()
    if client_url:
        try:
            parts = urlsplit(client_url)
            port = str(parts.port) if parts.port is not None else None
        except ValueError:
            return
        if parts.hostname in _LOOPBACK_HOSTS and port is not None and port != api_port:
            yield Finding(
                "warning",
                "public-url",
                f"CLIENT_URL points at local port {port}, but this instance serves the web UI "
                f"on {api_port}; QDash links would miss it (a Docker Compose .env sets the "
                "Compose UI port)",
            )
        return
    ui_port = env.get("UI_PORT", "").strip()
    # A value that is not a port is an error of its own and is never repeated here.
    if _is_decimal(ui_port) and ui_port != api_port:
        yield Finding(
            "warning",
            "public-url",
            f"UI_PORT={ui_port} makes QDash links point at port {ui_port}, but this instance "
            f"serves the web UI on {api_port}; unset UI_PORT unless a proxy serves it there",
        )


def validate_config(
    inputs: ConfigInputs,
    effective: Mapping[str, str],
    view: ConfigView,
    *,
    container: bool,
) -> list[Finding]:
    """Every problem of the configuration; errors first, then warnings, then notes."""
    findings = [
        *_sdk_findings(inputs, effective),
        *_number_findings(inputs, effective, view),
        *_yaml_findings(effective),
    ]
    if container:
        findings.append(
            Finding(
                "note",
                "container",
                "running in a container: Docker Compose values such as MONGO_HOST=mongo and "
                "/app paths are expected here and were not checked",
            )
        )
    else:
        findings.extend(_compose_findings(inputs, effective))
    order = {"error": 0, "warning": 1, "note": 2}
    return sorted(findings, key=lambda finding: order[finding.level])


def _display(value: Any) -> str:
    if value is None:
        return "(unset)"
    if isinstance(value, list):
        return os.pathsep.join(str(entry) for entry in value) if value else "(none)"
    return str(value)


def _rows(data: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    for key, value in data.items():
        if isinstance(value, dict):
            yield from _rows(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


def render_view(view: ConfigView, *, show_sources: bool) -> list[str]:
    """The text of ``view``: one section per group, sources in brackets when asked for."""
    data = view.data
    lines = [f"QDash server configuration ({data['mode']})", f"  home: {_display(data['home'])}"]
    if show_sources:
        lines[-1] += f"  [{view.sources['home']}]"
    for section, values in data.items():
        if not isinstance(values, dict):
            continue
        lines.append(f"{section}:")
        rows = list(_rows(values))
        width = max(len(key) for key, _ in rows)
        for key, value in rows:
            line = f"  {key:<{width}}  {_display(value)}"
            if show_sources:
                line += f"  [{view.sources.get(f'{section}.{key}', 'default')}]"
            lines.append(line)
    return lines


def view_json(view: ConfigView, *, show_sources: bool) -> dict[str, Any]:
    """The JSON document of ``view``; ``sources`` only when asked for."""
    document = dict(view.data)
    if show_sources:
        document["sources"] = dict(sorted(view.sources.items()))
    return document


def _write(text: str) -> None:
    sys.stdout.write(text + "\n")


def _resolve(
    options: ConfigOptions, environ: Mapping[str, str] | None, cwd: Path | None
) -> tuple[ConfigInputs, dict[str, str], ConfigView] | None:
    from qdash.runtime.env_file import EnvFileError

    try:
        return resolve_view(options, environ, cwd=cwd)
    except EnvFileError as exc:
        sys.stderr.write(f"qdash: error: {exc}\n")
        return None


def run_view(
    options: ConfigOptions,
    *,
    show_sources: bool = False,
    as_json: bool = False,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> int:
    """``qdash server config view``: 0, or 2 when ``--env-file`` cannot be read."""
    resolved = _resolve(options, environ, cwd)
    if resolved is None:
        return EXIT_USAGE
    _inputs, _effective, view = resolved
    if as_json:
        _write(json.dumps(view_json(view, show_sources=show_sources), indent=2))
    else:
        for line in render_view(view, show_sources=show_sources):
            _write(line)
    return EXIT_OK


def run_validate(
    options: ConfigOptions,
    *,
    as_json: bool = False,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    container: bool | None = None,
) -> int:
    """``qdash server config validate``: 0 when valid, 1 on an error, 2 for a bad ``--env-file``."""
    resolved = _resolve(options, environ, cwd)
    if resolved is None:
        return EXIT_USAGE
    inputs, effective, view = resolved
    findings = validate_config(
        inputs, effective, view, container=in_container() if container is None else container
    )
    errors = [finding for finding in findings if finding.level == "error"]
    if as_json:
        document = {
            "ok": not errors,
            "mode": inputs.mode,
            **{
                key: [
                    {"code": finding.code, "message": finding.message}
                    for finding in findings
                    if finding.level == level
                ]
                for key, level in (("errors", "error"), ("warnings", "warning"), ("notes", "note"))
            },
        }
        _write(json.dumps(document, indent=2))
    else:
        for finding in findings:
            _write(f"{finding.level}: {finding.message} [{finding.code}]")
        warnings = sum(finding.level == "warning" for finding in findings)
        if errors:
            _write(f"{len(errors)} error(s), {warnings} warning(s)")
        else:
            _write(f"configuration is valid ({inputs.mode}); {warnings} warning(s)")
    return EXIT_INVALID if errors else EXIT_OK
