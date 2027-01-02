"""Small devices, profiles and ops for the Workflow Core V2 tests."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import numpy as np

from qdash.workflow.core.operation import Device, TaskRun
from qdash.workflow.core.policy import fused
from qdash.workflow.core.resources import Claim, ResourceSpec
from qdash.workflow.core.scheduler import OpOutcome

from ._sim_model import SimProfile

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from qdash.plugin_sdk import SchedulingContext, SchedulingOp
    from qdash.workflow.core.operation import Batch, ParamKey
    from qdash.workflow.core.policy import Context
    from qdash.workflow.core.scheduler import Scheduler


def line_adjacency(n: int) -> dict[str, frozenset[str]]:
    return {str(i): frozenset(str(j) for j in (i - 1, i + 1) if 0 <= j < n) for i in range(n)}


def line_device(
    n: int = 4,
    *,
    mux_size: int = 2,
    extra: Mapping[str, ResourceSpec] | None = None,
    drive_extra: Mapping[str, Iterable[Claim]] | None = None,
) -> Device:
    """``n`` qubits on a line; ``mux_size`` qubits share an exclusive readout module."""
    resources: dict[str, ResourceSpec] = dict(extra or {})
    wiring: dict[tuple[str, str], frozenset[Claim]] = {}
    for i in range(n):
        qid = str(i)
        drive, readout = f"drive:{qid}", f"ro:{i // mux_size}"
        resources[drive] = ResourceSpec(drive)
        resources[readout] = ResourceSpec(readout)
        extra_claims = frozenset((drive_extra or {}).get(qid, ()))
        wiring[(qid, "drive")] = frozenset({Claim(drive)}) | extra_claims
        wiring[(qid, "readout")] = frozenset({Claim(readout)})
    muxes = {str(i): f"mux:{i // mux_size}" for i in range(n)}
    return Device(f"line-{n}", resources, wiring, line_adjacency(n), muxes=muxes)


def profile(**overrides: Any) -> SimProfile:
    settings: dict[str, Any] = {
        "name": "test",
        "stage_fixed_s": {"prepare": 1.0},
        "default_acquire_s": 1.0,
        "default_analyze_s": 0.5,
    }
    settings.update(overrides)
    return SimProfile(**settings)


def op(
    op_id: str,
    sites: Iterable[str],
    *,
    reads: Iterable[tuple[str, str]] = (),
    writes: Iterable[tuple[str, str]] = (),
    task: str = "T",
    step: str = "s",
    **fields: Any,
) -> TaskRun:
    return TaskRun(
        op_id=op_id,
        step_id=step,
        call_id=task,
        task_name=task,
        sites=tuple(sites),
        reads=frozenset(reads),
        writes=frozenset(writes),
        **fields,
    )


def complete(
    engine: Scheduler,
    batch: Batch,
    now: float,
    outputs: Mapping[str, Mapping[ParamKey, Any]] | None = None,
    *,
    failed: Iterable[str] = (),
) -> None:
    """Complete a running ``batch``: the ``failed`` ops fail, every other op succeeds
    publishing ``outputs[op_id]``, or ``1.0`` for each of its declared writes."""
    given = outputs or {}
    failing = set(failed)
    outcomes = {
        op.op_id: (
            OpOutcome("failed", error="failed")
            if op.op_id in failing
            else OpOutcome(
                "succeeded", published=given.get(op.op_id, dict.fromkeys(op.writes, 1.0))
            )
        )
        for op in batch.ops
    }
    engine.complete_batch(batch.batch_id, outcomes, now)


def hashed_value(
    op: TaskRun, key: tuple[str, str], inputs: Mapping[tuple[str, str], Any], *_rest: Any
) -> int:
    """A value that depends only on the op, the key and the inputs it was bound to."""
    text = repr((op.op_id.split("~", 1)[0], key, sorted(inputs.items(), key=repr)))
    return int(hashlib.sha256(text.encode()).hexdigest()[:12], 16)


class RandomPolicy:
    """Proposes random subsets, in random order, randomly fused; never stalls on purpose."""

    def __init__(self, seed: int) -> None:
        self._rng = np.random.default_rng(seed)

    def select(self, view: Context) -> tuple[Any, ...]:
        candidates = list(view.ready)
        self._rng.shuffle(candidates)
        chosen = [op for op in candidates if self._rng.random() < 0.6]
        if bool(self._rng.random() < 0.5):
            proposed = list(fused(view, chosen))
        else:
            proposed = [view.batch((op,)) for op in chosen]
        if view.in_flight == 0 and not any(view.can_admit(batch) for batch in proposed):
            # Nothing chosen can start and nothing runs: add the first candidate that can.
            alone = (view.batch((op,)) for op in candidates)
            first = next((batch for batch in alone if view.can_admit(batch)), None)
            proposed += [] if first is None else [first]
        return tuple(proposed)


class LastTargetFirst:
    """A lab's own policy, as a plugin writes it: the highest target first, one op per call."""

    name = "last-target-first"

    def select(
        self, ready: tuple[SchedulingOp, ...], context: SchedulingContext
    ) -> Iterable[SchedulingOp]:
        return sorted(ready, key=lambda op: -int(op.target.split("-")[0]))


class NothingPolicy:
    def select(self, view: Context) -> tuple[Any, ...]:
        return ()
