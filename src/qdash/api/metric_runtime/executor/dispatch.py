"""Run a worker request in the transport its settings select."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, overload

from qdash.api.metric_runtime.executor import local_transport, socket_transport
from qdash.api.metric_runtime.executor.settings import RuntimeSettings, load_settings

if TYPE_CHECKING:
    from qdash.api.metric_runtime.broker import BrokerHandler
    from qdash.api.metric_runtime.executor.protocol import (
        CatalogOutcome,
        EvaluateOutcome,
        WorkerOutcome,
    )
    from qdash.api.metric_runtime.types import (
        CatalogRequestDict,
        EvaluateRequestDict,
        WorkerRequestDict,
    )


@overload
def run_worker(
    request: CatalogRequestDict,
    broker: BrokerHandler | None = None,
    settings: RuntimeSettings | None = None,
) -> CatalogOutcome: ...
@overload
def run_worker(
    request: EvaluateRequestDict,
    broker: BrokerHandler | None = None,
    settings: RuntimeSettings | None = None,
) -> EvaluateOutcome: ...
def run_worker(
    request: WorkerRequestDict,
    broker: BrokerHandler | None = None,
    settings: RuntimeSettings | None = None,
) -> WorkerOutcome[Any]:
    """Run one worker request to completion, in the runner or locally per ``settings.mode``.

    Raises:
        RunnerUnavailableError: If the metric runner cannot be reached (socket mode).
        QueueFullError: If no worker slot frees up in time.
        WorkerFailure: On timeout, output overflow or a crash without result.
        ScriptFailure: If the worker reports a script-level failure.
    """
    settings = settings or load_settings()
    if settings.mode == "local":
        return local_transport.run_local_bounded(request, broker, settings)
    return socket_transport.run_socket(request, broker, settings)


def catalog(source: str, settings: RuntimeSettings | None = None) -> CatalogOutcome:
    """Compile ``source`` in a worker and return its metric metadata (no data access)."""
    return run_worker({"mode": "catalog", "source": source}, None, settings)


def evaluate(
    *,
    source: str,
    metric_id: str,
    chip_id: str,
    start: str,
    end: str,
    params: dict[str, Any],
    broker: BrokerHandler,
    settings: RuntimeSettings | None = None,
    targets: list[str] | None = None,
) -> EvaluateOutcome:
    """Evaluate one metric of ``source`` over the chip, reading data through ``broker``.

    ``targets`` selects the qubits or directed pairs (``"0>1"``) a series metric is evaluated
    for; scalar metrics take none and are evaluated for the whole chip.
    """
    request: EvaluateRequestDict = {
        "mode": "evaluate",
        "source": source,
        "metric_id": metric_id,
        "chip_id": chip_id,
        "start": start,
        "end": end,
        "params": params,
    }
    if targets is not None:
        request["targets"] = list(targets)
    return run_worker(request, broker, settings)
