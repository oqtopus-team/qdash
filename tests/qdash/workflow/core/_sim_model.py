"""What only the simulator needs of a hardware profile: analysis and commit costs, and a
refresh-load feasibility check of a plan."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from qdash.workflow.core.operation import STAGES, Device, HardwareProfile, TaskRun
from qdash.workflow.core.resources import ResourceSpec

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


@dataclass(frozen=True)
class SimProfile(HardwareProfile):
    """A hardware profile with the analysis and commit seconds a simulated op also takes."""

    analyze_s_by_task: Mapping[str, float] = field(default_factory=dict)
    default_analyze_s: float = 0.5
    commit_s: float = 0.01

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(
            self, "analyze_s_by_task", MappingProxyType(dict(self.analyze_s_by_task))
        )
        durations = [self.default_analyze_s, self.commit_s, *self.analyze_s_by_task.values()]
        if any(not math.isfinite(v) or v < 0 for v in durations):
            raise ValueError("profile costs and durations must be finite and >= 0")

    def estimate_analyze_duration(self, op: TaskRun) -> float:
        return self.analyze_s_by_task.get(op.task_name, self.default_analyze_s)

    def stage_durations(self, targets: int, acquire_s: float) -> dict[str, float]:
        """Seconds per hardware stage of one call with ``targets`` targets whose slowest
        acquisition takes ``acquire_s``."""
        durations = {stage: self.stage_s(stage, targets) for stage in STAGES}
        durations["arm_acquire"] += acquire_s
        return durations


@dataclass(frozen=True)
class FeasibilityReport:
    """Refresh load per resource against its capacity.

    ``loads[r]`` is :math:`\\rho_r = \\sum_{o \\ni r} a_o d_o / L_o`: each op ``o`` that
    claims ``r`` with amount ``a_o``, runs ``d_o`` seconds and stays valid ``L_o`` seconds
    must be re-run that often to stay valid. ``rho_r > cap_r`` means no schedule keeps every
    output valid at once. The bound assumes unbatched calls, so batching can only help.
    """

    loads: Mapping[str, float]
    capacities: Mapping[str, float]
    infeasible: tuple[str, ...]
    bottlenecks: tuple[tuple[str, float], ...]

    @property
    def feasible(self) -> bool:
        return not self.infeasible


def analyze_feasibility(
    ops: Iterable[TaskRun], device: Device, profile: HardwareProfile, *, top: int = 5
) -> FeasibilityReport:
    """Flag resources whose refresh load exceeds capacity, and the top bottlenecks."""
    specs = {**device.resources, **profile.resource_specs()}
    loads: dict[str, float] = {}
    for op in ops:
        ttl = op.validity_ttl_s
        if ttl is None or op.is_barrier:
            continue
        rate = profile.estimate_hardware_duration((op,)) / ttl
        for claim in (*device.op_claims(op), *profile.host_claims(op)):
            spec = specs.get(claim.resource) or ResourceSpec(claim.resource)
            if spec.kind == "mode":
                continue
            amount = 1.0 if spec.kind == "exclusive" else claim.amount
            loads[claim.resource] = loads.get(claim.resource, 0.0) + amount * rate
    capacities = {r: (specs[r].capacity if r in specs else 1.0) for r in sorted(loads, key=str)}
    ratio = {r: loads[r] / capacities[r] for r in capacities}
    infeasible = tuple(r for r in capacities if ratio[r] > 1.0 + 1e-12)
    ranked = sorted(ratio.items(), key=lambda item: (-item[1], item[0]))[:top]
    return FeasibilityReport(
        loads=MappingProxyType(dict(loads)),
        capacities=MappingProxyType(capacities),
        infeasible=infeasible,
        bottlenecks=tuple(ranked),
    )
