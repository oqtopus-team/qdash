"""Authoring calibrations: declare tasks once, then list steps of calls on targets.

```python
specs = [
    TaskSpec("CheckRabi", reads=("qubit_frequency",), writes=("rabi_amplitude",)),
    TaskSpec("CreateHPIPulse", reads=("rabi_amplitude",), writes=("hpi_amplitude",)),
    TaskSpec("CheckCR", reads=("control.hpi_amplitude", "target.hpi_amplitude"),
             writes=("cr_amplitude",)),
]
plan = (
    PlanBuilder("bring-up")
    .add_1q("pulses", ["0", "1", "2"], [TaskCall("CheckRabi"), TaskCall("CreateHPIPulse")])
    .add_2q("cr", [("0", "1")], [TaskCall("CheckCR")])
    .build(specs)
)
```

Steps carry no barrier: an op waits only for the ops whose outputs it reads (or whose
inputs it overwrites), so qubit 0 may start ``cr`` while qubit 2 is still in ``pulses``. Add
:meth:`PlanBuilder.barrier` only when the science needs the whole chip settled first.

Parameter references in ``TaskSpec.reads`` and ``writes`` resolve per site: ``"name"`` is the
site's own key, ``"control.name"`` and ``"target.name"`` the first and second qubit of a
coupling, ``"qubits.name"`` every qubit of the site, and ``"chip.name"`` one chip-wide key.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import KW_ONLY, dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from qdash.workflow.core.dependencies import derive_rw_dependencies
from qdash.workflow.core.operation import (
    BARRIER_TASK,
    ParamKey,
    TargetId,
    TaskRun,
    check_limit,
    check_ttl,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

__all__ = ["CalibrationPlan", "PlanBuilder", "TaskCall", "TaskSpec", "resolve_on_failure"]

OnFailure = Literal["stop", "continue"]


def resolve_on_failure(on_failure: str | None, *, continue_on_failure: bool) -> OnFailure:
    """A call's failure policy: its own ``on_failure``, else its step's
    ``continue_on_failure``."""
    if on_failure == "continue" or (on_failure is None and continue_on_failure):
        return "continue"
    return "stop"


@dataclass(frozen=True)
class TaskSpec:
    """What a task reads and writes, which roles of its site it drives, and for how long
    its outputs stay valid.

    ``fusable=False`` means the task measures one target per hardware call (it has no batch
    runner). ``max_batch_size`` bounds a batch of its ops (its runner's and its backend's
    bound; ``None``: the profile's alone), ``disjoint_resources`` keeps ops that share an
    exclusive device resource out of one batch, and ``batch_mode`` is how its runner
    measures a batch (``None`` without a runner). ``outputs_optional`` means a successful
    result may leave declared outputs out,
    as a QDash ``BaseTask`` may. Everything from ``mode`` on is keyword-only, so a call
    written for an older field order fails instead of binding to the wrong field.
    """

    name: str
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    roles: tuple[str, ...] = ("drive", "readout")
    default_ttl_s: float | None = None
    tolerance: float | None = None
    _: KW_ONLY
    mode: str = "default"
    fusable: bool = True
    outputs_optional: bool = False
    read_groups: tuple[tuple[str, ...], ...] = ()
    """Reads that are alternatives for one input, in lookup order; see ``TaskRun.alternatives``."""
    output_writes: tuple[tuple[str, tuple[str, ...]], ...] = ()
    """Each output's write references, in order (a subset of ``writes``); see
    ``TaskRun.output_writes``. Empty when the task does not say which output writes what."""
    max_batch_size: int | None = None
    disjoint_resources: bool = False
    batch_mode: str | None = None

    def __post_init__(self) -> None:
        check_ttl(self.default_ttl_s, f"task {self.name!r}")
        check_limit(f"task {self.name!r}: max_batch_size", self.max_batch_size)


@dataclass(frozen=True)
class TaskCall:
    """One call of a task in a step; ``call_id`` defaults to the task name and must be given
    when the same task appears twice in a step.

    Calls run in order on each target. ``on_failure="stop"`` skips the target's later calls
    in the step when this one fails; ``"continue"`` lets them run. ``input`` overrides
    calibration inputs; ``update_params=False`` measures without writing the results to
    the store. ``run_defaults`` are shared run fallbacks below ``run``, applied only to run
    parameters the task declares (a workflow's ``default_run_parameters``).
    """

    name: str
    call_id: str | None = None
    run: Mapping[str, Any] | None = None
    input: Mapping[str, Any] | None = None
    update_params: bool = True
    on_failure: OnFailure = "stop"
    intentional_couplings: tuple[tuple[str, str], ...] = ()
    ttl_s: float | None = None
    # Keyword-only and last, so positional calls written before it bind as they did.
    run_defaults: Mapping[str, Any] | None = field(default=None, kw_only=True)
    fusable: bool = field(default=True, kw_only=True)
    """``False`` keeps each of the call's ops in a hardware call of its own (a step's
    ``batch=False``), whatever its task supports; ops on independent hardware still run
    at once."""

    def __post_init__(self) -> None:
        check_ttl(self.ttl_s, f"call {self.resolved_call_id!r}")

    @property
    def resolved_call_id(self) -> str:
        return self.call_id or self.name


@dataclass(frozen=True)
class CalibrationPlan:
    """Canonical ordered ops, their derived dependencies, and a stable digest."""

    name: str
    ops: tuple[TaskRun, ...]
    dependencies: Mapping[str, frozenset[str]]
    digest: str

    @property
    def writes(self) -> tuple[ParamKey, ...]:
        """Every key the plan produces: the snapshot that must be valid at the end."""
        return tuple(dict.fromkeys(key for op in self.ops for key in sorted(op.writes)))


def resolve_param(site: str, ref: str) -> tuple[ParamKey, ...]:
    """ParamStore keys a parameter reference names on ``site``."""
    scope, dot, name = ref.partition(".")
    if not dot:
        return ((site, ref),)
    qubits = TargetId(site).qubits
    if scope == "chip":
        return (("chip", name),)
    if scope == "qubits":
        return tuple((qid, name) for qid in qubits)
    if scope in ("control", "target"):
        if len(qubits) != 2:
            raise ValueError(f"{ref!r} needs a coupling site, got {site!r}")
        return ((qubits[0] if scope == "control" else qubits[1], name),)
    raise ValueError(f"unknown parameter scope {scope!r} in {ref!r}")


@dataclass
class _Step:
    step_id: str
    sites: tuple[str, ...]
    calls: tuple[TaskCall, ...]
    priorities: Mapping[str, int] = field(default_factory=dict)
    batch_hints: Mapping[str, str] = field(default_factory=dict)


def _per_site(
    step_id: str,
    sites: Sequence[str],
    priorities: Mapping[str, int] | None,
    batch_hints: Mapping[str, str] | None,
) -> tuple[dict[str, int], dict[str, str]]:
    """``priorities`` and ``batch_hints`` as copies, refusing a site the step lacks."""
    given = {**(priorities or {}), **(batch_hints or {})}
    unknown = sorted(set(given) - set(sites))
    if unknown:
        raise ValueError(f"step {step_id!r} has no sites {unknown} to rank or hint")
    return dict(priorities or {}), dict(batch_hints or {})


@dataclass
class PlanBuilder:
    """Builder of a :class:`CalibrationPlan` from steps of task calls."""

    name: str = "recipe"
    _entries: list[_Step | OnFailure] = field(default_factory=list)
    """Steps, and barriers by their ``on_failure``."""

    def add_sites(
        self,
        step_id: str,
        sites: Iterable[str],
        calls: Sequence[TaskCall],
        *,
        priorities: Mapping[str, int] | None = None,
        batch_hints: Mapping[str, str] | None = None,
    ) -> PlanBuilder:
        """A step running ``calls`` in order on each site (qubit, coupling, or MUX).

        ``priorities`` and ``batch_hints`` give a site's ops their ``TaskRun.priority``
        (default 0) and ``TaskRun.batch_hint`` (default none): soft preferences that never
        make an op wait.
        """
        call_ids = [call.resolved_call_id for call in calls]
        if len(set(call_ids)) != len(call_ids):
            raise ValueError(f"step {step_id!r} repeats a call_id: {call_ids}")
        if any(isinstance(e, _Step) and e.step_id == step_id for e in self._entries):
            raise ValueError(f"step {step_id!r} is already in the recipe")
        unique = tuple(dict.fromkeys(sites))
        ranks, hints = _per_site(step_id, unique, priorities, batch_hints)
        self._entries.append(_Step(step_id, unique, tuple(calls), ranks, hints))
        return self

    def add_rounds(
        self,
        step_id: str,
        rounds: Sequence[Sequence[str]],
        calls: Sequence[TaskCall],
        *,
        priorities: Mapping[str, int] | None = None,
        batch_hints: Mapping[str, str] | None = None,
    ) -> PlanBuilder:
        """A step running ``calls`` on the sites of each round, round after round: a round
        starts once every op before it ended, however it ended (see :meth:`barrier`).
        ``priorities`` and ``batch_hints`` apply as in :meth:`add_sites`."""
        sites = [site for round_ in rounds for site in round_]
        if not rounds or not all(rounds):
            raise ValueError(f"step {step_id!r} has an empty round: {list(map(list, rounds))}")
        if len(set(sites)) != len(sites):
            raise ValueError(f"step {step_id!r} runs a site twice in its rounds: {sites}")
        ranks, hints = _per_site(step_id, sites, priorities, batch_hints)
        first = set(rounds[0])
        self.add_sites(
            step_id,
            rounds[0],
            calls,
            priorities={site: rank for site, rank in ranks.items() if site in first},
            batch_hints={site: hint for site, hint in hints.items() if site in first},
        )
        for round_ in rounds[1:]:
            later = _Step(step_id, tuple(round_), tuple(calls), ranks, hints)
            self._entries.extend(["continue", later])
        return self

    def add_1q(
        self, step_id: str, targets: Iterable[str | int], calls: Sequence[TaskCall]
    ) -> PlanBuilder:
        return self.add_sites(step_id, (TargetId.qubit(q).id for q in targets), calls)

    def add_2q(
        self,
        step_id: str,
        couplings: Iterable[tuple[str | int, str | int] | str],
        calls: Sequence[TaskCall],
    ) -> PlanBuilder:
        sites = (c if isinstance(c, str) else TargetId.coupling(*c).id for c in couplings)
        return self.add_sites(step_id, sites, calls)

    def barrier(self, *, on_failure: OnFailure = "stop") -> PlanBuilder:
        """Make every later op wait for every earlier one. With ``"stop"``, an earlier op
        that did not succeed (before any ordering barrier in between, too) skips every later
        one; with ``"continue"``, the barrier only orders, and a failure skips only the later
        ops that depend on it, unless a stopping barrier before it was skipped."""
        self._entries.append(on_failure)
        return self

    def build(self, task_specs: Mapping[str, TaskSpec] | Iterable[TaskSpec]) -> CalibrationPlan:
        specs = (
            dict(task_specs)
            if isinstance(task_specs, Mapping)
            else {spec.name: spec for spec in task_specs}
        )
        ops: list[TaskRun] = []
        barriers = 0
        for entry in self._entries:
            if not isinstance(entry, _Step):
                barriers += 1
                ops.append(
                    TaskRun(
                        op_id=f"barrier:{barriers}",
                        step_id=f"barrier:{barriers}",
                        call_id="barrier",
                        task_name=BARRIER_TASK,
                        sites=(),
                        roles=(),
                        on_failure=entry,
                    )
                )
                continue
            for site in entry.sites:
                previous: frozenset[str] = frozenset()
                for call in entry.calls:
                    spec = specs.get(call.name)
                    if spec is None:
                        raise ValueError(f"no TaskSpec for task {call.name!r}")
                    lowered = _lower(
                        entry.step_id,
                        site,
                        call,
                        spec,
                        previous,
                        priority=entry.priorities.get(site, 0),
                        batch_hint=entry.batch_hints.get(site),
                    )
                    ops.append(lowered)
                    previous = frozenset({lowered.op_id})
        frozen = tuple(ops)
        payload = json.dumps(
            [op.to_json() for op in frozen], sort_keys=True, separators=(",", ":"), default=str
        )
        return CalibrationPlan(
            name=self.name,
            ops=frozen,
            dependencies=MappingProxyType(derive_rw_dependencies(frozen)),
            digest=hashlib.sha256(payload.encode()).hexdigest(),
        )


def _lower(
    step_id: str,
    site: str,
    call: TaskCall,
    spec: TaskSpec,
    after: frozenset[str],
    *,
    priority: int = 0,
    batch_hint: str | None = None,
) -> TaskRun:
    reads = frozenset(k for ref in spec.reads for k in resolve_param(site, ref))
    alternatives = tuple(
        tuple(dict.fromkeys(k for ref in group for k in resolve_param(site, ref)))
        for group in spec.read_groups
        if group
    )
    writes = (
        frozenset(k for ref in spec.writes for k in resolve_param(site, ref))
        if call.update_params
        else frozenset()
    )
    return TaskRun(
        op_id=f"{step_id}:{call.resolved_call_id}@{site}",
        step_id=step_id,
        call_id=call.resolved_call_id,
        task_name=spec.name,
        sites=(site,),
        reads=reads,
        writes=writes,
        roles=spec.roles,
        intentional_couplings=frozenset(call.intentional_couplings),
        on_failure=call.on_failure,
        validity_ttl_s=call.ttl_s if call.ttl_s is not None else spec.default_ttl_s,
        tolerance=spec.tolerance,
        mode=spec.mode,
        run_params=MappingProxyType(dict(call.run or {})),
        input_params=MappingProxyType(dict(call.input or {})),
        run_defaults=MappingProxyType(dict(call.run_defaults or {})),
        after=after,
        # Input overrides apply per call on the single-target path; a fused batch runner
        # resolves its own inputs and would silently ignore them.
        fusable=spec.fusable and call.fusable and len(call.input or {}) == 0,
        optional_writes=writes if spec.outputs_optional else frozenset(),
        alternatives=alternatives,
        update_params=call.update_params,
        output_writes=(
            tuple(
                (name, tuple(k for ref in refs for k in resolve_param(site, ref)))
                for name, refs in spec.output_writes
            )
            if call.update_params
            else ()
        ),
        priority=priority,
        batch_hint=batch_hint,
        max_batch_size=spec.max_batch_size,
        disjoint_resources=spec.disjoint_resources,
    )
