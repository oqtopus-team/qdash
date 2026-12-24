"""One batch-runner interface for every task, including plugin contract 1.0 batch tasks.

The executor resolves a task's runner once per batch with :func:`resolve_batch_runner`
and hands it to the parameter resolver and artifact extraction, so every batch step
drives the same runner. A task that provides a ``BatchRunner`` (plugin SDK 1.1 and
later) gets it back unchanged. A task without one runs its batches with ``batch_run`` as
plugins built for contract 1.0 do; :class:`LegacyBatchRunner` maps that ``batch_run`` and
the optional legacy hooks onto the same interface, so no other engine module branches on
them.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from qdash.plugin_sdk import BatchRunner

if TYPE_CHECKING:
    from qdash.plugin_sdk import (
        InputParameterModel,
        PostProcessResult,
        RunParameterModel,
        RunResult,
    )
    from qdash.workflow.engine.task.types import TaskProtocol


class TaskBatchRunner(Protocol):
    """The batch hooks the engine calls; a plugin ``BatchRunner`` satisfies it.

    It differs from ``BatchRunner`` only in that :meth:`run` may return ``None``, as a
    contract 1.0 ``batch_run`` may.
    """

    def prepare_inputs(self, backend: Any, qid: str) -> None:
        """Resolve ``qid``'s own calibration inputs before its run parameters are recorded."""
        ...

    def input_parameters(self, qid: str) -> "Mapping[str, InputParameterModel] | None":
        """The inputs resolved for ``qid``, or ``None`` when none were."""
        ...

    def record_run_parameters(self, qid: str) -> None:
        """Keep the run parameters the task just resolved and recorded for ``qid``."""
        ...

    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        """Receive each MUX representative with the qubits of its MUX that still run."""
        ...

    def run(self, backend: Any, qids: list[str]) -> "RunResult | None":
        """Measure every qid of the batch once."""
        ...

    def post_run_parameters(self, qid: str) -> "Mapping[str, RunParameterModel] | None":
        """``qid``'s run parameters when :meth:`run` changed them, else ``None``."""
        ...

    def extract_raw_data(
        self, backend: Any, run_result: "RunResult", qids: list[str]
    ) -> dict[str, list[Any]] | None:
        """Raw artifacts grouped by qid, or ``None`` to leave them to the task."""
        ...

    def postprocess(
        self, backend: Any, execution_id: str, run_result: "RunResult", qid: str
    ) -> "PostProcessResult | None":
        """``qid``'s postprocess result, or ``None`` to leave it to the task's ``postprocess``."""
        ...


@runtime_checkable
class PostBatchRunParametersTask(Protocol):
    """A contract 1.0 batch task that reports a qid's run parameters as ``batch_run`` measured.

    The executor records each qid's run parameters before ``batch_run``. A task whose
    batch run changes a qid's measurement (for example a retry that widens one qubit's
    sweep) implements this optional hook so that qid's record names what ran.
    """

    def post_batch_run_parameters(self, qid: str) -> "dict[str, RunParameterModel] | None":
        """``qid``'s own run parameters when ``batch_run`` changed them, else ``None``."""
        ...


class LegacyBatchRunner:
    """Run a task without a ``BatchRunner`` through its contract 1.0 ``batch_run``.

    ``post_batch_run_parameters`` and ``prepare_batch_mux_participants`` are optional
    task hooks of that contract; ``prepare_batch_mux_participants`` was never part of
    the plugin SDK. Per-qid inputs are not resolved, raw data is left to the task's
    ``extract_batch_raw_data``, and each qid goes to the task's ``postprocess``, as before
    ``BatchRunner`` existed.
    """

    def __init__(self, task: "TaskProtocol") -> None:
        self._task = task

    def prepare_inputs(self, backend: Any, qid: str) -> None:
        """Resolve nothing: a contract 1.0 batch records no per-qid inputs."""

    def input_parameters(self, qid: str) -> "Mapping[str, InputParameterModel] | None":
        """``None``: a contract 1.0 batch resolves no per-qid inputs."""
        return None

    def record_run_parameters(self, qid: str) -> None:
        """Keep nothing: ``batch_run`` reads the task's shared run parameters."""

    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        """Forward the participants to the task's ``prepare_batch_mux_participants``."""
        prepare = getattr(self._task, "prepare_batch_mux_participants", None)
        if callable(prepare):
            prepare(participants_by_rep)

    def run(self, backend: Any, qids: list[str]) -> "RunResult | None":
        """Run the task's ``batch_run``."""
        return self._task.batch_run(backend, qids)

    def post_run_parameters(self, qid: str) -> "Mapping[str, RunParameterModel] | None":
        """The task's ``post_batch_run_parameters`` for ``qid``, when it has the hook."""
        if isinstance(self._task, PostBatchRunParametersTask):
            return self._task.post_batch_run_parameters(qid)
        return None

    def extract_raw_data(
        self, backend: Any, run_result: "RunResult", qids: list[str]
    ) -> dict[str, list[Any]] | None:
        """``None``, so the task's ``extract_batch_raw_data`` extracts the raw data."""
        return None

    def postprocess(
        self, backend: Any, execution_id: str, run_result: "RunResult", qid: str
    ) -> "PostProcessResult | None":
        """``None``, so the task's ``postprocess`` postprocesses each qid, as before."""
        return None


def resolve_batch_runner(task: "TaskProtocol") -> TaskBatchRunner:
    """The runner that measures ``task``'s batches.

    The task's own ``batch_runner`` when it is a ``BatchRunner``; otherwise a
    :class:`LegacyBatchRunner` over its ``batch_run``.
    """
    runner = task.batch_runner
    if isinstance(runner, BatchRunner):
        return runner
    return LegacyBatchRunner(task)
