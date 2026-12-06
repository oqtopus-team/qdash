"""Socket mode: the API as a client of the ``metric-runner`` container.

The wire protocol is in ``agent-runtime/metric-runner/protocol.ts``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import socket
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from qdash.api.metric_runtime.executor.errors import (
    MetricRuntimeError,
    QueueFullError,
    RunnerUnavailableError,
    WorkerFailure,
)
from qdash.api.metric_runtime.executor.protocol import (
    TIME_LIMIT_ANSWER,
    WireMessage,
    WorkerOutcome,
    encode_answer,
    is_json_object,
    outcome,
    serve_call,
)
from qdash.api.metric_runtime.executor.settings import (
    DEFAULT_BROKER_CONCURRENCY,
    RuntimeSettings,
    output_limit_message,
    time_limit_message,
)

if TYPE_CHECKING:
    from qdash.api.metric_runtime.broker import BrokerHandler
    from qdash.api.metric_runtime.types import WorkerRequestDict

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 2
"""Version of the API ⇄ runner protocol (``v`` of the request line)."""
CONNECT_TIMEOUT_SECONDS = 2.0
"""How long connecting to the runner socket may take."""
ADMISSION_TIMEOUT_SECONDS = 30.0
"""How long the runner may take to accept or refuse a job (its queue wait is shorter)."""
DEADLINE_GRACE_SECONDS = 15.0
"""Time after the run's time limit before the API gives up on the runner."""
EXPIRED_SEND_SECONDS = 1.0
"""How long sending the ``Time limit exceeded`` answer may take."""
MESSAGE_LIMIT_BYTES = 1024 * 1024
"""Longest runner line other than ``result``."""
RESULT_SLACK_BYTES = 1024
"""Room for the ``type`` field the runner adds to the worker's result line."""
_FAILURE_MESSAGE_CHARS = 2000
_UNAVAILABLE = "try again shortly or ask an administrator to check the metric-runner service"


class _Expired(Exception):
    """A deadline passed while waiting for the runner."""


class RunnerConnection:
    """Newline-delimited JSON over one runner connection, with bounded lines."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._buffer = bytearray()
        self._scanned = 0
        self._eof = False

    def send_line(self, line: bytes, deadline: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _Expired
        self._sock.settimeout(remaining)
        try:
            self._sock.sendall(line + b"\n")
        except TimeoutError as exc:
            raise _Expired from exc

    def read_line(self, limit: int, deadline: float) -> bytes | None:
        """The next line without its newline, or ``None`` once the runner closed.

        Lines already received are returned even after ``deadline``; waiting for more
        data past it raises :class:`_Expired`.
        """
        while True:
            newline = self._buffer.find(b"\n", self._scanned)
            if newline != -1:
                if newline > limit:
                    raise WorkerFailure("Metric script runner sent an oversized message")
                line = bytes(self._buffer[:newline])
                del self._buffer[: newline + 1]
                self._scanned = 0
                return line
            self._scanned = len(self._buffer)
            if len(self._buffer) > limit:
                raise WorkerFailure("Metric script runner sent an oversized message")
            if self._eof:
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _Expired
            self._sock.settimeout(remaining)
            try:
                chunk = self._sock.recv(64 * 1024)
            except TimeoutError as exc:
                raise _Expired from exc
            except OSError:
                chunk = b""
            if not chunk:
                self._eof = True
            else:
                self._buffer.extend(chunk)

    def read_message(self, limit: int, deadline: float) -> dict[str, object] | None:
        """The next line as a JSON object with a string ``type``, or ``None`` once closed."""
        line = self.read_line(limit, deadline)
        if line is None:
            return None
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WorkerFailure("Metric script runner sent a malformed message") from exc
        if not is_json_object(message) or not isinstance(message.get("type"), str):
            raise WorkerFailure("Metric script runner sent a malformed message")
        if message["type"] != "result" and len(line) > MESSAGE_LIMIT_BYTES:
            raise WorkerFailure("Metric script runner sent an oversized message")
        return message


@dataclass(frozen=True)
class Acceptance:
    """The limits the runner adopted in its ``accepted`` line."""

    timeout_seconds: float
    queue_seconds: float


def acceptance(reply: WireMessage, waited: float) -> Acceptance:
    """Validate an ``accepted`` line received ``waited`` seconds after the request was sent.

    Missing or old acceptance fields fail closed.
    """
    version = reply.get("v")
    adopted = reply.get("timeout_seconds")
    queued = reply.get("queue_seconds")
    if (
        type(version) is not int
        or version != PROTOCOL_VERSION
        or not isinstance(adopted, (int, float))
        or isinstance(adopted, bool)
        or (isinstance(adopted, float) and not math.isfinite(adopted))
        or adopted <= 0
        or not isinstance(queued, (int, float))
        or isinstance(queued, bool)
        or not 0 <= queued <= min(waited, ADMISSION_TIMEOUT_SECONDS)
    ):
        raise WorkerFailure("Metric script runner sent malformed acceptance limits")
    return Acceptance(timeout_seconds=float(adopted), queue_seconds=float(queued))


def _connect(path: str) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(CONNECT_TIMEOUT_SECONDS)
    try:
        sock.connect(path)
    except OSError as exc:
        sock.close()
        logger.warning("Metric script runner at %s is not reachable: %s", path, exc)
        raise RunnerUnavailableError(
            f"The metric script runner is not available; {_UNAVAILABLE}"
        ) from exc
    return sock


def _text(value: object) -> str:
    return str(value)[:_FAILURE_MESSAGE_CHARS] if value is not None else ""


def refusal(message: WireMessage) -> MetricRuntimeError:
    """The runner's ``error`` line (sent instead of ``accepted``) as an exception."""
    code = message.get("code")
    detail = _text(message.get("message"))
    if code == "queue_full":
        return QueueFullError("Metric script evaluation queue is full; try again shortly")
    logger.warning("Metric script runner refused a job (%s): %s", code, detail)
    return WorkerFailure(f"Metric script runner refused the request: {detail or code}")


def failure(message: WireMessage, settings: RuntimeSettings) -> MetricRuntimeError:
    """The runner's ``failed`` line as an exception, worded like local mode.

    ``runner_error`` (the runner could not prepare or start the worker) is an
    infrastructure fault, not a script result, so it is reported like an unreachable
    runner (HTTP 503) and never recorded as an invalid revision.
    """
    code = message.get("code")
    if code == "timeout":
        return WorkerFailure(time_limit_message(settings))
    if code == "output_limit":
        return WorkerFailure(output_limit_message(settings))
    text = _text(message.get("message")) or "Metric script worker failed without a result"
    if code == "runner_error":
        logger.warning("Metric script runner could not run the job: %s", text)
        return RunnerUnavailableError(f"{text}; {_UNAVAILABLE}")
    lines = _text(message.get("stderr_tail")).strip().splitlines()
    tail = f": {lines[-1]}" if lines else ""
    logger.info("Metric script job failed (%s): %s", code, text)
    return WorkerFailure(f"{text}{tail}")


def relay_call(
    connection: RunnerConnection,
    message: WireMessage,
    broker: BrokerHandler | None,
    deadline: float,
    concurrency: int = DEFAULT_BROKER_CONCURRENCY,
) -> None:
    """Answer one ``call`` from the broker; refuse it once the deadline has passed.

    A call that arrives after ``deadline``, or whose answer is only ready after it, gets
    the ``Time limit exceeded`` answer instead of data and raises :class:`_Expired`.
    """
    envelope = {"type": "answer"}
    encoded = serve_call(
        broker,
        {"op": message.get("op"), "args": message.get("args")},
        deadline,
        concurrency,
        envelope,
    )
    if encoded is None:
        with contextlib.suppress(OSError, _Expired):
            connection.send_line(
                encode_answer(TIME_LIMIT_ANSWER, envelope),
                time.monotonic() + EXPIRED_SEND_SECONDS,
            )
        raise _Expired
    try:
        connection.send_line(encoded, deadline)
    except OSError as exc:
        # The runner ended the job; its last line (if any) is still readable.
        logger.debug("Metric script runner closed while answering: %s", exc)


def run_socket(
    request: WorkerRequestDict, broker: BrokerHandler | None, settings: RuntimeSettings
) -> WorkerOutcome[Any]:
    """Send ``request`` to the metric runner and serve its calls until the job ends."""
    try:
        line = json.dumps(
            {
                "v": PROTOCOL_VERSION,
                **request,
                "memory_mb": settings.memory_mb,
                "timeout_seconds": settings.timeout_seconds,
            },
            allow_nan=False,
        ).encode()
    except ValueError as exc:
        raise WorkerFailure("Metric script parameters must be finite numbers") from exc
    sock = _connect(settings.socket_path)
    try:
        return converse(RunnerConnection(sock), line, broker, settings)
    finally:
        # Closing is the cancel signal: the runner kills a job whose client is gone.
        sock.close()


def converse(
    connection: RunnerConnection,
    request_line: bytes,
    broker: BrokerHandler | None,
    settings: RuntimeSettings,
) -> WorkerOutcome[Any]:
    """Run one job over ``connection``: admission, relayed calls, then its result."""
    sent_at = time.monotonic()
    admission = sent_at + ADMISSION_TIMEOUT_SECONDS
    unavailable = f"The metric script runner did not take the job; {_UNAVAILABLE}"
    try:
        connection.send_line(request_line, admission)
        reply = connection.read_message(MESSAGE_LIMIT_BYTES, admission)
    except (_Expired, OSError) as exc:
        logger.warning("Metric script runner did not answer the request: %r", exc)
        raise RunnerUnavailableError(unavailable) from exc
    if reply is None:
        logger.warning("Metric script runner closed the connection before accepting a job")
        raise RunnerUnavailableError(unavailable)
    if reply["type"] == "error":
        raise refusal(reply)
    if reply["type"] != "accepted":
        raise WorkerFailure(f"Metric script runner sent an unexpected '{reply['type']}' message")
    job_id = reply.get("job_id")
    logger.debug("Metric script job %s accepted", job_id)

    limits = acceptance(reply, time.monotonic() - sent_at)
    # Anchor to our send time, adding only the runner's measured queue duration. This
    # deducts round-trip transport and delayed handling without comparing process clocks.
    # A runner must never increase the API's configured budget (including test budgets
    # below the runner's minimum).
    settings = replace(
        settings, timeout_seconds=min(settings.timeout_seconds, limits.timeout_seconds)
    )
    data_deadline = sent_at + limits.queue_seconds + settings.timeout_seconds
    deadline = data_deadline + DEADLINE_GRACE_SECONDS
    limit = max(settings.output_limit_bytes + RESULT_SLACK_BYTES, MESSAGE_LIMIT_BYTES)
    try:
        while True:
            message = connection.read_message(limit, deadline)
            if time.monotonic() >= deadline:
                # Share the time-limit handler below with expiries raised by read_message.
                raise _Expired  # noqa: TRY301
            if message is None:
                # The runner ends every job it accepted with `result` or `failed`; a bare
                # close means it stopped (crash or shutdown), not that the script failed.
                logger.warning("Metric script runner closed job %s without a result", job_id)
                raise RunnerUnavailableError(
                    f"The metric script runner stopped before the job finished; {_UNAVAILABLE}"
                )
            kind = message["type"]
            if kind == "call":
                relay_call(connection, message, broker, data_deadline, settings.broker_concurrency)
            elif kind == "result":
                return outcome(message)
            elif kind == "failed":
                raise failure(message, settings)
            else:
                raise WorkerFailure(f"Metric script runner sent an unexpected '{kind}' message")
    except _Expired as exc:
        logger.warning(
            "Metric script job %s gave no result within its time limit; cancelling", job_id
        )
        raise WorkerFailure(time_limit_message(settings)) from exc
