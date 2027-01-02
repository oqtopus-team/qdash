"""The runner a task hands QDash to measure several qids in one experiment.

Batching has three parts, each declared by the side that knows it:

* :class:`~qdash.plugin_sdk.BatchCapability`, a backend capability: what the hardware can
  measure in one call (the most qubits or couplings per batch) and which batches the backend
  forms without being asked.
* :class:`BatchSpec`, from :attr:`BatchRunner.batch_spec`: what one task's runner can
  measure in one call (its own bound, its mode, what it batches, and whether its targets
  must not share hardware).
* :class:`BatchRunner`, from ``BaseTask.batch_runner``: the hooks that measure a batch.

QDash's scheduler sizes each batch by the smaller of the two bounds, keeps the targets of
one batch off shared hardware when the spec's ``disjoint_resources`` asks it to, and then
calls the runner. A task without a runner,
or a backend without a ``BatchCapability``, runs one target per call.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal, get_args

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk.parameters import InputParameterModel, RunParameterModel
    from qdash.plugin_sdk.results import PostProcessResult, RunResult

__all__ = ["BatchMode", "BatchRunner", "BatchSpec"]

BatchMode = Literal["simultaneous", "session_sequential"]
"""How a batch runner measures its targets: in one simultaneous acquisition
(``"simultaneous"``), or one after another in one backend session (``"session_sequential"``)."""

BatchTargetKind = Literal["one_qubit", "two_qubit", "any"]
"""What a batch holds: qubits, couplings, or either."""

BatchGrouping = Literal["any", "mux", "none"]
"""Which targets gain from sharing a batch: any, those of one MUX, or none."""

_BATCH_MODES: Final[frozenset[str]] = frozenset(get_args(BatchMode))
_BATCH_TARGET_KINDS: Final[frozenset[str]] = frozenset(get_args(BatchTargetKind))
_BATCH_GROUPINGS: Final[frozenset[str]] = frozenset(get_args(BatchGrouping))


@dataclass(frozen=True)
class BatchSpec:
    """What one batch of a task's runner may hold, as the runner declares it.

    The runner's half of the batch bound; the backend's half is its ``BatchCapability``.

    QDash never puts more targets in one batch than :attr:`max_targets`, nor more than the
    backend's ``BatchCapability`` allows for the targets' kind.

    Attributes:
        max_targets: The most targets one batch measures.
        mode: How the runner measures them (see :data:`BatchMode`); a backend may batch
            the modes its ``BatchCapability.auto_batch_modes`` lists without being asked.
        target_kind: What the runner batches.
        disjoint_resources: Whether the targets of one batch must claim no exclusive
            hardware resource in common, such as two qubits of one MUX.
        grouping: Which targets gain from sharing a batch. ``"any"``: a step batches them when
            it asks to, or when the backend batches ``mode`` unasked. ``"mux"``: a step that
            does not say whether to batch also batches the qubits of each MUX together, as
            the runner measures a MUX in one acquisition; one that asks to batch is not held
            to one MUX. ``"none"``: the runner would measure a batch one target after another,
            so each target keeps a call of its own.

    Raises:
        ValueError: ``max_targets`` is below 1, or ``mode``, ``target_kind`` or ``grouping``
            is unknown.
    """

    max_targets: int = 1
    mode: BatchMode = "session_sequential"
    target_kind: BatchTargetKind = "any"
    disjoint_resources: bool = False
    grouping: BatchGrouping = "any"

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_targets, bool)
            or not isinstance(self.max_targets, int)
            or self.max_targets < 1
        ):
            msg = f"BatchSpec.max_targets must be an int of at least 1, got {self.max_targets!r}"
            raise ValueError(msg)
        if self.mode not in _BATCH_MODES:
            msg = f"BatchSpec.mode {self.mode!r} is unknown: use one of {sorted(_BATCH_MODES)}"
            raise ValueError(msg)
        if self.target_kind not in _BATCH_TARGET_KINDS:
            msg = (
                f"BatchSpec.target_kind {self.target_kind!r} is unknown: use one of "
                f"{sorted(_BATCH_TARGET_KINDS)}"
            )
            raise ValueError(msg)
        if self.grouping not in _BATCH_GROUPINGS:
            msg = (
                f"BatchSpec.grouping {self.grouping!r} is unknown: use one of "
                f"{sorted(_BATCH_GROUPINGS)}"
            )
            raise ValueError(msg)
        if not isinstance(self.disjoint_resources, bool):
            msg = f"BatchSpec.disjoint_resources must be a bool, got {self.disjoint_resources!r}"
            raise TypeError(msg)


# Hooks removed from the batch runner contract, each with the hook that replaces it.
_REMOVED_RUNNER_HOOKS = {
    "prepare_inputs": "resolve_inputs(backend, qid) -> None",
}


def _removed_hooks_error(
    cls: type, contract: type, removed_hooks: Mapping[str, str], contract_name: str
) -> TypeError | None:
    """The error for a ``contract`` subclass that defines or inherits a removed hook.

    Every class in ``cls``'s MRO outside ``contract``'s own is checked, so a hook a plain
    mixin contributes is refused like one the subclass defines itself. ``None`` when
    ``cls`` has none of ``removed_hooks``.
    """
    owners = [owner for owner in cls.__mro__ if owner not in contract.__mro__]
    found: dict[str, type] = {}
    for name in removed_hooks:
        owner = next((owner for owner in owners if name in vars(owner)), None)
        if owner is not None:
            found[name] = owner
    if not found:
        return None
    hooks = ", ".join(
        name if owner is cls else f"{name} (from {owner.__module__}.{owner.__name__})"
        for name, owner in found.items()
    )
    replacements = "; ".join(f"{name} -> {removed_hooks[name]}" for name in found)
    return TypeError(
        f"{cls.__qualname__} defines {hooks}, which the {contract_name} contract no longer "
        f"calls; implement the replacement instead: {replacements}"
    )


class BatchRunner(ABC):
    """How a task measures a batch of qids in one run.

    A task opts into batch execution by returning a runner from
    :attr:`BaseTask.batch_runner <qdash.plugin_sdk.BaseTask.batch_runner>`. A runner
    usually holds per-qid state for one batch, so a task creates one per task instance,
    typically with ``functools.cached_property``.

    Batch execution runs neither the task's ``resolve_inputs`` nor its ``prepare_run``. For
    each qid, after applying the qid's re-execution snapshot, the task runner calls
    :meth:`resolve_inputs`, records :meth:`input_parameters`, calls the task's
    ``resolve_run_parameters`` and records the run parameters, and then calls
    :meth:`record_run_parameters`. It then calls :meth:`prepare_mux_participants` and
    :meth:`run` once for every qid, re-records each :meth:`post_run_parameters`, saves
    :meth:`extract_raw_data` (or, when that returns ``None``, the task's
    ``extract_raw_data`` for each qid), and postprocesses each qid with
    :meth:`postprocess`, or with the task's ``postprocess`` when that returns ``None``.

    Every hook takes its arguments in the order ``(backend, qids | qid, run_result)``, as
    the task's hooks do.

    Only :meth:`run` is required; every other hook defaults to doing nothing. Defining
    the removed ``prepare_inputs``, directly or through a mixin, raises ``TypeError``
    when the class is created; implement :meth:`resolve_inputs` instead.

    :attr:`batch_spec` says what one batch may hold; the default, ``BatchSpec()``, lets a
    batch hold one target measured in a session of its own.
    """

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        error = _removed_hooks_error(cls, BatchRunner, _REMOVED_RUNNER_HOOKS, "batch runner")
        if error is not None:
            raise error

    @property
    def batch_spec(self) -> BatchSpec:
        """What one batch of this runner may hold (see :class:`BatchSpec`).

        QDash reads its bounds from a task built without parameters, and its ``grouping``
        from one built with a call's run parameters, so only ``grouping`` may depend on those;
        nothing in it may depend on one run's targets.
        """
        return BatchSpec()

    def resolve_inputs(self, backend: Any, qid: str) -> None:
        """Resolve ``qid``'s own calibration inputs before its run parameters are recorded.

        The task runner calls this right after it applies ``qid``'s snapshot, so a
        re-execution resolves the snapshot's inputs. The default does nothing.
        """

    def input_parameters(self, qid: str) -> Mapping[str, InputParameterModel] | None:
        """The inputs resolved for ``qid``, which the task runner records on its result.

        Return ``None`` when the runner resolved no inputs for ``qid``; the default.
        """
        return None

    def record_run_parameters(self, qid: str) -> None:
        """Keep the run parameters the task just resolved and recorded for ``qid``.

        The task runner calls this after the task's ``resolve_run_parameters`` for ``qid``,
        while the task's ``run_parameters`` hold ``qid``'s values, so a runner whose
        qids may have different run parameters (each replaying its own snapshot) can
        measure each with its own. The default does nothing.
        """

    def prepare_mux_participants(self, participants_by_rep: Mapping[str, list[str]]) -> None:
        """Receive each MUX representative with the qubits of its MUX that still run.

        Each list starts with the representative. Every batch replaces the previous
        value, and a batch that fans out no MUX-level result passes ``{}``. The default
        does nothing.
        """

    @abstractmethod
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        """Measure every qid of the batch and return one result for all of them.

        :meth:`postprocess` (or the task's ``postprocess``) receives the returned result
        once per qid and reports that qid's own R² in ``quality_metrics``.
        """

    def post_run_parameters(self, qid: str) -> Mapping[str, RunParameterModel] | None:
        """``qid``'s run parameters when :meth:`run` changed them, else ``None``.

        The task runner re-records them on ``qid``'s result after :meth:`run`, also when
        :meth:`run` raised, so a qid whose measurement differed from what was recorded
        before the run (such as a retry with a wider sweep) names what ran. The default
        returns ``None``.
        """
        return None

    def extract_raw_data(
        self, backend: Any, qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]] | None:
        """Return raw artifacts grouped by qid for the batch result, or ``None``.

        Each list follows the rules of :meth:`BaseTask.extract_raw_data
        <qdash.plugin_sdk.BaseTask.extract_raw_data>`; a qid left out saves nothing.
        ``None``, the default, extracts each qid with the task's ``extract_raw_data``
        from the batch ``run_result``.
        """
        return None

    def postprocess(
        self, backend: Any, qid: str, run_result: RunResult
    ) -> PostProcessResult | None:
        """Postprocess ``qid`` from a batch ``run_result``, or return ``None`` to use ``task.postprocess``.

        The task runner calls this once for each qid of the batch, after
        :meth:`extract_raw_data`. A runner overrides it when the batch result needs
        unwrapping before the task's single-qid ``postprocess`` can read it, such as
        a result that holds each qid's part separately or a qid the batch skipped.
        MUX members that a MUX-level result fans out to are always postprocessed by
        the task's ``postprocess``. ``None``, the default, passes ``run_result``
        unchanged to the task's ``postprocess``.
        """
        return None
