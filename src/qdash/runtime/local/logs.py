"""The log files of a local instance, for ``qdash server logs``.

The logs are read through descriptors that never follow a symbolic link, so only regular files
that are in ``<home>/logs`` itself are shown. Lines that may hold a credential are left out, as in
the output of a failed start.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.runtime.env_file import EnvFileError, instance_env_file, load_env_file
from qdash.runtime.instance import InstanceLayout, StateReadError, read_state
from qdash.runtime.local.report import open_regular_file
from qdash.runtime.supervisor import clean_log_line, secret_values

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from pathlib import Path

LOG_SUFFIX = ".log"


class LogsError(ValueError):
    """The logs directory or the requested log cannot be shown."""


@dataclass(frozen=True)
class ServiceLog:
    """One log: its file, and its last lines unless only the file was asked for."""

    path: Path
    lines: list[str] | None = None


@contextlib.contextmanager
def _open_directory(layout: InstanceLayout) -> Generator[int]:
    """A descriptor of ``<home>/logs``, which must be a directory and not a link to one."""
    try:
        directory = os.open(layout.logs_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError as exc:
        msg = f"no logs in {layout.logs_dir}"
        raise LogsError(msg) from exc
    except OSError as exc:
        msg = f"{layout.logs_dir} is not a readable directory of its own"
        raise LogsError(msg) from exc
    try:
        yield directory
    finally:
        os.close(directory)


def _log_names(directory: int) -> list[str]:
    """The regular ``.log`` files of ``directory``, by name without ``.log``."""
    with os.scandir(directory) as entries:
        return sorted(
            entry.name.removesuffix(LOG_SUFFIX)
            for entry in entries
            if entry.name.endswith(LOG_SUFFIX) and entry.is_file(follow_symlinks=False)
        )


def _select(layout: InstanceLayout, available: list[str], services: Sequence[str]) -> list[str]:
    """The names of ``available`` that ``services`` name, by log or by service name.

    A name only ever selects one of ``available``; it never becomes part of a path.
    """
    if not services:
        return available
    names: dict[str, str] = {}
    try:
        state = read_state(layout.state_file)
    except StateReadError:
        state = None
    for record in state.services if state is not None else ():
        log_name = record.log.rpartition("/")[2].removesuffix(LOG_SUFFIX)
        if log_name in available:
            names[record.name.casefold()] = log_name
    names |= {name.casefold(): name for name in available}
    selected: dict[str, None] = {}
    for service in services:
        name = names.get(service.casefold().removesuffix(LOG_SUFFIX))
        if name is None:
            msg = (
                f"no log of {service!r} in {layout.logs_dir}; "
                f"available: {', '.join(available) or 'none'}"
            )
            raise LogsError(msg)
        selected[name] = None
    return list(selected)


def _tail(directory: int, name: str, count: int, secrets: list[str]) -> list[str]:
    """The last ``count`` lines of a log, without credentials and terminal control sequences."""
    with open_regular_file(name + LOG_SUFFIX, directory=directory) as log:
        return [clean_log_line(line, secrets) for line in deque(log, maxlen=count)]


def _instance_secrets(layout: InstanceLayout) -> list[str]:
    """The secrets of this shell, of ``<home>/.env``, and those QDash generated."""
    env = dict(os.environ)
    secrets = secret_values(env)
    settings: dict[str, str] = {}
    with contextlib.suppress(EnvFileError):
        load_env_file(str(instance_env_file(layout.home)), settings)
    secrets += secret_values(settings)
    for path in (layout.credentials_file, layout.admin_credentials_file):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            secrets.append(str(json.loads(path.read_text(encoding="utf-8"))["password"]))
    with contextlib.suppress(OSError, ValueError):
        secrets.append(layout.agent_token_file.read_text(encoding="utf-8").strip())
    return [secret for secret in secrets if secret]


def list_logs(layout: InstanceLayout, services: Sequence[str]) -> dict[str, ServiceLog]:
    """The files of ``services``, or of every log when none is named.

    Raises:
        LogsError: There is no usable logs directory, or a name matches no log.
    """
    with _open_directory(layout) as directory:
        names = _select(layout, _log_names(directory), services)
    return {name: ServiceLog(layout.logs_dir / f"{name}{LOG_SUFFIX}") for name in names}


def read_logs(layout: InstanceLayout, services: Sequence[str], count: int) -> dict[str, ServiceLog]:
    """The last ``count`` lines of the logs :func:`list_logs` selects.

    Raises:
        LogsError: As :func:`list_logs`, or a log cannot be read.
    """
    secrets = _instance_secrets(layout)
    logs: dict[str, ServiceLog] = {}
    with _open_directory(layout) as directory:
        for name in _select(layout, _log_names(directory), services):
            path = layout.logs_dir / f"{name}{LOG_SUFFIX}"
            try:
                logs[name] = ServiceLog(path, _tail(directory, name, count, secrets))
            except OSError as exc:
                msg = f"cannot read {path}: {exc.strerror or exc}"
                raise LogsError(msg) from exc
    return logs
