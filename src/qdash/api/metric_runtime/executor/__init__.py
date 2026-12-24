"""Run metric script workers and serve their data requests.

Each validation (``catalog``) or evaluation runs ``qdash.api.metric_runtime.worker`` once.
In the default ``socket`` mode the API is only a client: it sends the job to the dedicated
``metric-runner`` container over a Unix socket and answers the worker's data requests,
relayed by the runner, through a :class:`~qdash.api.metric_runtime.broker.BrokerHandler`
until the runner reports the ``result`` (protocol in
``agent-runtime/metric-runner/protocol.ts``; the worker's own line protocol is in
:mod:`qdash.api.metric_runtime.worker`). The ``local`` mode spawns the worker as a subprocess of the API process
instead and exists for development only. Socket mode never falls back to local mode: an
unreachable runner is an error.

Settings (environment variables read per run, with defaults):

``METRIC_RUNNER_MODE`` (``socket``)
    ``socket`` sends jobs to the metric runner; ``local`` runs the worker inside the API
    process's container (development only, for example the host-side ``dev-api-local``,
    which has no metric runner socket).
``METRIC_RUNNER_SOCKET`` (``/run/metric-runner/metric.sock``)
    The metric runner's socket. When it is missing or refuses the connection, or the runner
    stops before a job ends, runs fail with :class:`RunnerUnavailableError` (HTTP 503).
``METRIC_SCRIPT_TIMEOUT_SECONDS`` (60)
    Wall-clock limit per run; the worker's processes are killed when it expires. The
    worker also sets ``RLIMIT_CPU`` to this value plus one second. The runner caps it at
    its own ``METRIC_RUNNER_MAX_TIMEOUT_SECONDS``.
``METRIC_SCRIPT_MEMORY_MB`` (1024)
    Address space the script may use on top of the interpreter and the preloaded
    numpy/scipy baseline (``RLIMIT_AS``), where the platform supports it. The runner caps
    it at ``METRIC_RUNNER_MAX_MEMORY_MB``.
``METRIC_SCRIPT_CONCURRENCY`` (2)
    Local mode only: workers running at once in this API process. A run that cannot start
    within :data:`.settings.QUEUE_WAIT_SECONDS` fails with :class:`QueueFullError` (HTTP 429). In
    socket mode the runner enforces one global limit (``METRIC_RUNNER_CONCURRENCY``)
    across every API process and answers ``queue_full`` instead.
``METRIC_BROKER_CONCURRENCY`` (4)
    Worker data requests this API process serves at once, in both modes. A request that
    cannot start within :data:`.protocol.BROKER_WAIT_SECONDS` (or before the time limit) is answered
    with an error the script sees per cell; the run itself continues. The limit also bounds
    how much database work can outlive runs that have already ended (see below).

Each data request gets the remaining run budget: the runner's adopted timeout less elapsed
transport and execution time in socket mode, or time left since worker start in local mode.
The broker turns it into a pymongo client-side operation timeout. When the limit passes
while a request is being served, its data is not sent: the worker gets a ``Time limit
exceeded`` error answer and the run fails with the time-limit message.

The worker's stdout is bounded to :data:`.settings.OUTPUT_LIMIT_BYTES`; script ``print`` output is
kept in a 16 KiB log.

Threat model
------------
Who can run code: project editors and owners (the same people who can save calibration
flows that run on hardware). Viewers can only evaluate scripts that were saved and
validated by an editor; draft evaluation and validation require editor rights.

Socket mode (deployments):

- The API keeps authentication, authorization, period and topology resolution, and all
  database access. It builds the broker, pinned to the caller's project, the evaluated chip
  and the period, before it connects. The request names no user or project; the runner
  cannot widen the scope, and the worker reads data only through the relayed broker.
- The runner (``agent-runtime/metric-runner/runner.ts``) is the only process of the
  ``metric-runner`` container: no network, read-only root, no credentials, and nothing
  shared with the Agent workspace. It admits jobs into a few global slots, starts each
  worker as the slot's own job uid with no capabilities and ``no_new_privs``, in a fresh
  private job directory, with an environment that holds only ``PATH``, ``PYTHONPATH``,
  ``HOME``/``TMPDIR``, locale and BLAS thread variables. On completion, timeout or
  disconnect it kills every process of the job uid and removes its files before the slot
  is reused.
- Resource bounds: the worker's rlimits (address space, CPU time, file size, process
  count), the runner's wall clock and stdout bound, and the container's CPU, memory and
  pids limits, which every job shares (there is no per-job cgroup). Workers raise their
  ``oom_score_adj`` to bias OOM victim selection toward workers; this does not guarantee
  supervisor survival. The API side also gives up :data:`.socket_transport.DEADLINE_GRACE_SECONDS` after the
  time limit and closes the connection, which makes the runner kill the job.
- Guardrails: an import allowlist and disabled builtins (:mod:`qdash.api.metric_runtime.policy`), which catch
  mistakes and make intent explicit. They are not a sandbox; the boundary is the job uid
  in the ``metric-runner`` container.

Local mode (development only): the worker runs as the API container's user with the API's
network and filesystem view. Its environment is scrubbed (:func:`.local_transport.scrubbed_env`) and the
rlimits, timeout and output bounds apply, but nothing else separates it from the API. Do
not use it where untrusted editors can save scripts.
"""

from qdash.api.metric_runtime.executor.dispatch import catalog, evaluate, run_worker
from qdash.api.metric_runtime.executor.errors import (
    MetricRuntimeError,
    QueueFullError,
    RunnerUnavailableError,
    ScriptFailure,
    WorkerFailure,
)
from qdash.api.metric_runtime.executor.local_transport import SOURCE_ROOT, scrubbed_env
from qdash.api.metric_runtime.executor.protocol import (
    CatalogOutcome,
    EvaluateOutcome,
    WorkerOutcome,
)
from qdash.api.metric_runtime.executor.settings import (
    DEFAULT_BROKER_CONCURRENCY,
    DEFAULT_CONCURRENCY,
    DEFAULT_MEMORY_MB,
    DEFAULT_SOCKET_PATH,
    DEFAULT_TIMEOUT_SECONDS,
    OUTPUT_LIMIT_BYTES,
    RunnerMode,
    RuntimeSettings,
    load_settings,
)
from qdash.api.metric_runtime.executor.socket_transport import MESSAGE_LIMIT_BYTES

__all__ = [
    "DEFAULT_BROKER_CONCURRENCY",
    "DEFAULT_CONCURRENCY",
    "DEFAULT_MEMORY_MB",
    "DEFAULT_SOCKET_PATH",
    "DEFAULT_TIMEOUT_SECONDS",
    "MESSAGE_LIMIT_BYTES",
    "OUTPUT_LIMIT_BYTES",
    "SOURCE_ROOT",
    "CatalogOutcome",
    "EvaluateOutcome",
    "MetricRuntimeError",
    "QueueFullError",
    "RunnerMode",
    "RunnerUnavailableError",
    "RuntimeSettings",
    "ScriptFailure",
    "WorkerFailure",
    "WorkerOutcome",
    "catalog",
    "evaluate",
    "load_settings",
    "run_worker",
    "scrubbed_env",
]
