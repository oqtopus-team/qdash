"""The plugin SDK 1.5.0 contract for batching and scheduling.

A batch runner written before ``BatchSpec`` keeps working: it declares one target per batch,
so QDash never fuses its targets unless it says more. A backend without a
``BatchCapability`` batches nothing. ``TargetPlanner`` is the only planning plugin
contract: the retired scheduler plugin types are gone, and a ``TargetPlannerSpec`` is a name
and a target, with no ``kind`` left to choose.
"""

from __future__ import annotations

from typing import Any

import pytest
from typing_extensions import override

import qdash.plugin_sdk as sdk
from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    BatchCapability,
    BatchRunner,
    BatchSpec,
    RunResult,
    TargetPlannerSpec,
)
from qdash.plugin_sdk.stability import PUBLIC_API_STABILITY
from qdash.workflow.core.operation import HardwareProfile
from qdash.workflow.planning.lowering import task_batch_spec, task_spec_from_base_task

RETIRED = (
    "OneQubitScheduleInput",
    "TwoQubitScheduleInput",
    "SchedulePlan",
    "OneQubitSchedulerPlugin",
    "TwoQubitSchedulerPlugin",
    "ResourceConflictOneQubitScheduler",
    "ResourceConflictTwoQubitScheduler",
)


class LegacyRunner(BatchRunner):
    """A runner written against SDK 1.4.0: no ``batch_spec`` of its own."""

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        return RunResult(raw_result=dict.fromkeys(qids, 0.0))


class LegacyTask(BaseTask):
    name = "LegacyBatched"
    backend = "lab"
    task_type = "qubit"

    @property
    @override
    def batch_runner(self) -> BatchRunner | None:
        return LegacyRunner()

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=0.0)

    @override
    def postprocess(self, backend: BaseBackend, qid: str, run_result: RunResult) -> Any:
        return self.accept(outputs={})


def test_the_contract_is_1_5_0() -> None:
    assert sdk.PLUGIN_SDK_API_VERSION == "1.5.0"
    for name in ("BatchCapability", "BatchMode", "BatchSpec"):
        assert name in sdk.__all__
        assert PUBLIC_API_STABILITY[name] == "experimental"


@pytest.mark.parametrize("name", RETIRED)
def test_the_v1_scheduler_plugin_types_are_retired(name: str) -> None:
    assert name not in sdk.__all__
    assert not hasattr(sdk, name)
    assert name not in PUBLIC_API_STABILITY


def test_a_backend_names_no_retired_planning_hook() -> None:
    assert not hasattr(BaseBackend, "default_one_qubit_scheduler_plugin")
    assert not hasattr(BaseBackend, "default_two_qubit_scheduler_plugin")
    # The backend's manifest names its default planners.
    assert not hasattr(BaseBackend, "default_target_planner")


def test_a_target_planner_spec_takes_no_kind() -> None:
    assert TargetPlannerSpec(name="lab-cr", target="lab:Planner").target == "lab:Planner"
    assert not hasattr(sdk, "SchedulerSpec")
    with pytest.raises(TypeError, match="kind"):
        TargetPlannerSpec(
            name="lab-cr",
            target="lab:One",
            kind="target_planner",  # ty: ignore[unknown-argument]
        )


def test_a_runner_written_before_batch_spec_batches_one_target() -> None:
    assert LegacyRunner().batch_spec == BatchSpec()
    assert task_batch_spec(LegacyTask) == BatchSpec(max_targets=1)
    spec = task_spec_from_base_task(
        LegacyTask, batch_capability=BatchCapability(max_one_qubit_batch=16)
    )
    # Batchable, but at most one target per call: nothing is fused.
    assert spec.fusable and spec.max_batch_size == 1 and not spec.disjoint_resources


def test_a_backend_without_a_batch_capability_batches_nothing() -> None:
    assert HardwareProfile.from_capability(None).max_batch_size == 1
    assert BatchCapability().max_targets_for("one_qubit") == 1
    assert BatchCapability().auto_batch_modes == frozenset()


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"max_targets": 0}, "max_targets must be an int of at least 1"),
        ({"max_targets": True}, "max_targets must be an int of at least 1"),
        ({"mode": "parallel"}, "mode 'parallel' is unknown"),
        ({"target_kind": "mux"}, "target_kind 'mux' is unknown"),
    ],
)
def test_a_malformed_batch_spec_is_refused(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        BatchSpec(**fields)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"max_one_qubit_batch": 0}, "max_one_qubit_batch must be an int of at least 1"),
        ({"max_two_qubit_batch": 1.5}, "max_two_qubit_batch must be an int of at least 1"),
        ({"auto_batch_modes": frozenset({"eager"})}, "unknown modes \\['eager'\\]"),
    ],
)
def test_a_malformed_batch_capability_is_refused(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        BatchCapability(**fields)


def test_a_batch_capability_bounds_each_kind() -> None:
    capability = BatchCapability(max_one_qubit_batch=16, max_two_qubit_batch=8)

    assert capability.max_targets_for("one_qubit") == 16
    assert capability.max_targets_for("two_qubit") == 8
    assert capability.max_targets_for("any") == 16
    assert HardwareProfile.from_capability(capability).max_batch_size == 16
