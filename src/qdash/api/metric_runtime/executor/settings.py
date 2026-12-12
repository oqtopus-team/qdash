"""Limits of a metric script worker run, read from the environment per run."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Literal

logger = logging.getLogger(__name__)

RunnerMode = Literal["socket", "local"]

OUTPUT_LIMIT_BYTES = 8 * 1024 * 1024
QUEUE_WAIT_SECONDS = 5.0
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MEMORY_MB = 1024
DEFAULT_CONCURRENCY = 2
DEFAULT_BROKER_CONCURRENCY = 4
DEFAULT_RUNNER_MODE: RunnerMode = "socket"
DEFAULT_SOCKET_PATH = "/run/metric-runner/metric.sock"


@dataclass(frozen=True)
class RuntimeSettings:
    """Limits of one worker run and where it runs.

    ``concurrency`` and ``queue_wait_seconds`` apply to ``mode="local"`` only; the runner
    enforces its own global limit in socket mode. ``broker_concurrency`` bounds the data
    requests this process serves at once in either mode.
    """

    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    memory_mb: int = DEFAULT_MEMORY_MB
    concurrency: int = DEFAULT_CONCURRENCY
    queue_wait_seconds: float = QUEUE_WAIT_SECONDS
    output_limit_bytes: int = OUTPUT_LIMIT_BYTES
    mode: RunnerMode = DEFAULT_RUNNER_MODE
    socket_path: str = DEFAULT_SOCKET_PATH
    broker_concurrency: int = DEFAULT_BROKER_CONCURRENCY


def _env_number(name: str, default: float, minimum: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", name, raw)
        return default
    return max(minimum, value)


def _env_mode() -> RunnerMode:
    raw = (os.environ.get("METRIC_RUNNER_MODE") or "").strip().lower()
    if not raw:
        return DEFAULT_RUNNER_MODE
    if raw in ("socket", "local"):
        return raw
    logger.warning("Ignoring invalid METRIC_RUNNER_MODE=%r; using socket", raw)
    return DEFAULT_RUNNER_MODE


def load_settings() -> RuntimeSettings:
    """Read the runtime settings from the environment."""
    return RuntimeSettings(
        timeout_seconds=_env_number("METRIC_SCRIPT_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS, 1),
        memory_mb=int(_env_number("METRIC_SCRIPT_MEMORY_MB", DEFAULT_MEMORY_MB, 128)),
        concurrency=int(_env_number("METRIC_SCRIPT_CONCURRENCY", DEFAULT_CONCURRENCY, 1)),
        mode=_env_mode(),
        socket_path=(os.environ.get("METRIC_RUNNER_SOCKET") or "").strip() or DEFAULT_SOCKET_PATH,
        broker_concurrency=int(
            _env_number("METRIC_BROKER_CONCURRENCY", DEFAULT_BROKER_CONCURRENCY, 1)
        ),
    )


def time_limit_message(settings: RuntimeSettings) -> str:
    """The failure message of a run stopped at its time limit."""
    return (
        f"Metric script exceeded the {settings.timeout_seconds:g} s time limit "
        "(METRIC_SCRIPT_TIMEOUT_SECONDS) and was stopped"
    )


def output_limit_message(settings: RuntimeSettings) -> str:
    """The failure message of a run stopped at its stdout bound."""
    return (
        f"Metric script output exceeded {settings.output_limit_bytes // (1024 * 1024)} MiB "
        "and was stopped"
    )
