"""Serving worker data requests and turning the worker's result into an outcome.

Both transports use these: socket mode for the ``call`` lines the runner relays, local mode
for the worker's own ``CALL`` lines.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic

from typing_extensions import TypeIs, TypeVar

from qdash.api.lib.errors import OperationFailedError
from qdash.api.metric_runtime.executor.errors import ScriptFailure
from qdash.api.metric_runtime.executor.settings import DEFAULT_BROKER_CONCURRENCY
from qdash.api.metric_runtime.types import (
    BrokerAnswerDict,
    BrokerErrorAnswerDict,
    CatalogResultDict,
    DiagnosticDict,
    EvaluationResultDict,
)

if TYPE_CHECKING:
    from qdash.api.metric_runtime.broker import BrokerHandler

logger = logging.getLogger(__name__)

WireMessage = Mapping[str, object]
"""A JSON object received from the runner or the worker, not yet validated."""

BROKER_WAIT_SECONDS = 5.0
"""Longest wait for a free data request slot (shortened to the time left in the run)."""
ANSWER_LIMIT_BYTES = 32 * 1024 * 1024
"""Longest answer line the runner accepts (its ``ANSWER_MAX_BYTES``)."""
TIME_LIMIT_ANSWER: BrokerErrorAnswerDict = {"ok": False, "error": "Time limit exceeded"}
BUSY_ANSWER: BrokerErrorAnswerDict = {
    "ok": False,
    "error": "Metric data access is busy; try again shortly",
}

ResultT = TypeVar("ResultT", default=Any)


@dataclass
class WorkerOutcome(Generic[ResultT]):
    """A successful worker run; ``result`` is the worker's JSON for the request's mode."""

    result: ResultT
    log: str = ""
    log_truncated: bool = False
    skipped_limits: list[str] = field(default_factory=list)


CatalogOutcome = WorkerOutcome[CatalogResultDict]
EvaluateOutcome = WorkerOutcome[EvaluationResultDict]


_broker_slots_lock = threading.Lock()
_broker_slots: dict[int, threading.BoundedSemaphore] = {}


def broker_semaphore(concurrency: int) -> threading.BoundedSemaphore:
    """The process-wide data request slots for ``concurrency``."""
    with _broker_slots_lock:
        if concurrency not in _broker_slots:
            _broker_slots[concurrency] = threading.BoundedSemaphore(concurrency)
        return _broker_slots[concurrency]


def answer(
    broker: BrokerHandler | None,
    payload: WireMessage,
    *,
    deadline: float,
    concurrency: int = DEFAULT_BROKER_CONCURRENCY,
) -> BrokerAnswerDict:
    """Serve one data request, giving the broker the time left before ``deadline``.

    ``deadline`` is a :func:`time.monotonic` value. The caller must still check it after
    this returns: the answer of a request that finished late must not be sent.
    """
    if broker is None:
        return {"ok": False, "error": "Data access is not available while validating a script"}
    op = str(payload.get("op", ""))
    args = payload.get("args")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return TIME_LIMIT_ANSWER.copy()
    slots = broker_semaphore(concurrency)
    if not slots.acquire(timeout=min(remaining, BROKER_WAIT_SECONDS)):
        logger.info("Metric data request %s found every broker slot busy; refusing it", op)
        return BUSY_ANSWER.copy()
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return TIME_LIMIT_ANSWER.copy()
        data = broker.handle(op, args if isinstance(args, dict) else {}, timeout=remaining)
    except OperationFailedError as exc:
        # No HTTP handler sees this failure, so its cause is logged here under the error ID.
        logger.exception(
            "Broker request %s failed: code=%s error_id=%s",
            op,
            exc.code,
            exc.error_id,
            extra={"error_id": exc.error_id, "error_code": exc.code},
        )
        return {"ok": False, "error": f"{exc.message} (error ID: {exc.error_id})"}
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        message = str(detail) if detail is not None else str(exc)
        logger.debug("Broker request %s failed: %s", op, message)
        return {"ok": False, "error": message or type(exc).__name__}
    finally:
        slots.release()
    return {"ok": True, "data": data}


def encode_answer(answer: BrokerAnswerDict, envelope: dict[str, str]) -> bytes:
    """``answer`` as one JSON line body, replaced by an error when it cannot be sent."""
    try:
        encoded = json.dumps({**envelope, **answer}, allow_nan=False).encode()
    except (TypeError, ValueError):
        encoded = json.dumps({**envelope, "ok": False, "error": "Non-finite broker data"}).encode()
    if len(encoded) > ANSWER_LIMIT_BYTES:
        encoded = json.dumps(
            {**envelope, "ok": False, "error": "Broker data is too large"}
        ).encode()
    return encoded


def serve_call(
    broker: BrokerHandler | None,
    payload: WireMessage,
    deadline: float,
    concurrency: int,
    envelope: dict[str, str],
) -> bytes | None:
    """The encoded answer to one call, or ``None`` once ``deadline`` has passed.

    ``None`` is returned both when the call arrives after the deadline and when serving or
    encoding it ran past the deadline, so data finished late is never delivered.
    """
    if time.monotonic() >= deadline:
        return None
    reply = answer(broker, payload, deadline=deadline, concurrency=concurrency)
    encoded = encode_answer(reply, envelope)
    if time.monotonic() >= deadline:
        return None
    return encoded


def is_json_object(value: object) -> TypeIs[dict[str, object]]:
    """Whether decoded JSON is an object; JSON object keys are always strings."""
    return isinstance(value, dict)


def _is_diagnostic(value: object) -> TypeIs[DiagnosticDict]:
    """Whether a reported diagnostic is an object; the worker builds each with ``diagnostic``."""
    return isinstance(value, dict)


def outcome(final: WireMessage) -> WorkerOutcome[Any]:
    """Turn the worker's ``RESULT`` object into an outcome or a :class:`ScriptFailure`.

    ``final`` is a :class:`~qdash.api.metric_runtime.types.WorkerReplyDict` as sent, not
    validated; :func:`~qdash.api.metric_runtime.executor.run_worker` types the result by
    the request's mode.
    """
    log = str(final.get("log") or "")
    if not final.get("ok"):
        diagnostics = final.get("diagnostics")
        raise ScriptFailure(
            str(final.get("error") or "Metric script failed"),
            diagnostics=[d for d in diagnostics if _is_diagnostic(d)]
            if isinstance(diagnostics, list)
            else [],
            log=log,
        )
    skipped = final.get("skipped_limits")
    return WorkerOutcome(
        result=final.get("result") or {},
        log=log,
        log_truncated=bool(final.get("log_truncated")),
        skipped_limits=[str(name) for name in skipped] if isinstance(skipped, list) else [],
    )
