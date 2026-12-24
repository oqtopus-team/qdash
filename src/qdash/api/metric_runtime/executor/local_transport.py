"""Local mode: the worker as a subprocess of the API process (development only)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from typing_extensions import override

from qdash.api.metric_runtime.executor.errors import QueueFullError, WorkerFailure
from qdash.api.metric_runtime.executor.protocol import (
    WireMessage,
    WorkerOutcome,
    is_json_object,
    outcome,
    serve_call,
)
from qdash.api.metric_runtime.executor.settings import (
    RuntimeSettings,
    output_limit_message,
    time_limit_message,
)

if TYPE_CHECKING:
    from qdash.api.metric_runtime.broker import BrokerHandler
    from qdash.api.metric_runtime.types import WorkerRequestDict

logger = logging.getLogger(__name__)

STDERR_LIMIT_BYTES = 64 * 1024
WORKER_MODULE = "qdash.api.metric_runtime.worker"
SOURCE_ROOT = str(Path(__file__).resolve().parents[4])
"""Directory containing the ``qdash`` package; prepended to the worker's PYTHONPATH."""

_slots_lock = threading.Lock()
_slots: dict[int, threading.BoundedSemaphore] = {}
_local_mode_warned = threading.Event()


def local_semaphore(concurrency: int) -> threading.BoundedSemaphore:
    """The process-wide local worker slots for ``concurrency``."""
    with _slots_lock:
        if concurrency not in _slots:
            _slots[concurrency] = threading.BoundedSemaphore(concurrency)
        return _slots[concurrency]


def scrubbed_env() -> dict[str, str]:
    """The local worker's whole environment: no database settings, tokens or API keys."""
    python_path = [SOURCE_ROOT]
    inherited = os.environ.get("PYTHONPATH")
    if inherited is not None:
        python_path.extend(part for part in inherited.split(os.pathsep) if part)
    locale = os.environ.get("LANG") or "C.UTF-8"
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "PYTHONPATH": os.pathsep.join(dict.fromkeys(python_path)),
        "LANG": locale,
        "LC_ALL": os.environ.get("LC_ALL") or locale,
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        with contextlib.suppress(ProcessLookupError):
            process.kill()


class _StderrCollector(threading.Thread):
    """Drain the worker's stderr, keeping only the first bytes for diagnostics."""

    def __init__(self, stream: IO[bytes]) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self.data = bytearray()

    @override
    def run(self) -> None:
        while True:
            chunk = self._stream.read(4096)
            if not chunk:
                return
            if len(self.data) < STDERR_LIMIT_BYTES:
                self.data.extend(chunk[: STDERR_LIMIT_BYTES - len(self.data)])

    def text(self) -> str:
        return self.data.decode("utf-8", errors="replace")


def run_local_bounded(
    request: WorkerRequestDict, broker: BrokerHandler | None, settings: RuntimeSettings
) -> WorkerOutcome[Any]:
    """Run ``request`` in a local worker once one of the process's slots is free."""
    if not _local_mode_warned.is_set():
        _local_mode_warned.set()
        logger.warning(
            "METRIC_RUNNER_MODE=local: metric scripts run inside the API process; "
            "for development only"
        )
    slots = local_semaphore(settings.concurrency)
    if not slots.acquire(timeout=settings.queue_wait_seconds):
        raise QueueFullError("Metric script evaluation queue is full; try again shortly")
    try:
        return _run_local(request, broker, settings)
    finally:
        slots.release()


def local_reply(
    text: str, broker: BrokerHandler | None, deadline: float, concurrency: int
) -> bytes | None:
    """The answer line to the local worker's ``CALL`` line ``text``.

    ``None`` once ``deadline`` has passed (before or while serving the call): no data is
    written to the worker after its time limit.
    """
    try:
        call = json.loads(text[5:])
    except json.JSONDecodeError:
        call = {}
    if not isinstance(call, dict):
        call = {}
    encoded = serve_call(broker, call, deadline, concurrency, {})
    return None if encoded is None else encoded + b"\n"


def _run_local(
    request: WorkerRequestDict, broker: BrokerHandler | None, settings: RuntimeSettings
) -> WorkerOutcome[Any]:
    payload = {
        **request,
        "memory_mb": settings.memory_mb,
        "timeout_seconds": settings.timeout_seconds,
    }
    with tempfile.TemporaryDirectory(prefix="qdash-metric-") as workdir:
        process = subprocess.Popen(  # noqa: S603 - fixed interpreter and module
            [sys.executable, "-u", "-B", "-m", WORKER_MODULE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=scrubbed_env(),
            cwd=workdir,
            start_new_session=True,
        )
        if not (process.stdin and process.stdout and process.stderr):
            raise RuntimeError("Metric script subprocess was started without standard pipes")
        stderr = _StderrCollector(process.stderr)
        stderr.start()
        timed_out = threading.Event()

        def expire() -> None:
            timed_out.set()
            _kill_group(process)

        deadline = time.monotonic() + settings.timeout_seconds
        timer = threading.Timer(settings.timeout_seconds, expire)
        timer.daemon = True
        timer.start()
        final: WireMessage | None = None
        overflow = False
        try:
            process.stdin.write(json.dumps(payload).encode() + b"\n")
            process.stdin.flush()
            received = 0
            while True:
                remaining = settings.output_limit_bytes - received
                line = process.stdout.readline(remaining + 1)
                if not line:
                    break
                received += len(line)
                if received > settings.output_limit_bytes:
                    overflow = True
                    _kill_group(process)
                    break
                text = line.decode("utf-8", errors="replace").rstrip("\n")
                if text.startswith("CALL "):
                    reply = local_reply(text, broker, deadline, settings.broker_concurrency)
                    if reply is None:
                        # Past the time limit: stop now rather than answer late.
                        expire()
                        break
                    process.stdin.write(reply)
                    process.stdin.flush()
                elif text.startswith("RESULT "):
                    result = json.loads(text[7:])
                    if is_json_object(result):
                        final = result
                    break
        except (BrokenPipeError, ConnectionResetError, json.JSONDecodeError) as exc:
            logger.debug("Metric worker protocol ended early: %s", exc)
        finally:
            timer.cancel()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _kill_group(process)
                process.wait()
            _kill_group(process)
            stderr.join(timeout=1)
            for stream in (process.stdin, process.stdout, process.stderr):
                with contextlib.suppress(BrokenPipeError, OSError):
                    stream.close()
    if timed_out.is_set() and final is None:
        raise WorkerFailure(time_limit_message(settings))
    if overflow:
        raise WorkerFailure(output_limit_message(settings))
    if final is None:
        detail = stderr.text().strip().splitlines()
        tail = f": {detail[-1]}" if detail else ""
        raise WorkerFailure(
            f"Metric script worker exited with code {process.returncode} without a result{tail}"
        )
    return outcome(final)
