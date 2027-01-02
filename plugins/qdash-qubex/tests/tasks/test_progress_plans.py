"""Progress plans that Qubex tasks hand to the backend progress capture."""

import pytest

from qdash.plugin_sdk import ProgressPlan, RunParameterModel
from qdash.workflow.execution.progress import resolve_progress_plan
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron import CheckAdaptiveChevron
from qdash_qubex.tasks.one_qubit_coarse.check_ramsey import CheckRamsey
from qdash_qubex.tasks.one_qubit_coarse.check_t1_average import CheckT1Average
from qdash_qubex.tasks.one_qubit_coarse.check_t2_echo_average import CheckT2EchoAverage
from qdash_qubex.tasks.one_qubit_fine.create_drag_hpi_pulse import CreateDRAGHPIPulse
from qdash_qubex.tasks.one_qubit_fine.create_drag_pi_pulse import CreateDRAGPIPulse
from qdash_qubex.tasks.two_qubit.check_cross_resonance import CheckCrossResonance
from qdash_qubex.tasks.two_qubit.create_zx90 import CreateZX90


@pytest.mark.parametrize(
    ("task_cls", "expected"),
    [
        (CheckRamsey, ProgressPlan(2, 2)),
        (CreateDRAGHPIPulse, ProgressPlan(4, 4)),
        (CreateDRAGPIPulse, ProgressPlan(4, 4)),
        (CheckAdaptiveChevron, ProgressPlan(2, 4)),
        (CheckCrossResonance, ProgressPlan(4, 8)),
        (CreateZX90, ProgressPlan(3, 4)),
    ],
)
def test_fixed_sweep_tasks_declare_their_phase_range(
    task_cls: type[QubexTask], expected: ProgressPlan
) -> None:
    assert resolve_progress_plan(task_cls()) == expected


@pytest.mark.parametrize("task_cls", [CheckT1Average, CheckT2EchoAverage])
def test_averaged_tasks_plan_one_phase_per_run(task_cls: type[QubexTask]) -> None:
    task = task_cls()
    assert resolve_progress_plan(task) == ProgressPlan(10, 10)

    task.run_parameters["n_runs"] = RunParameterModel(value=3, value_type="int")

    assert resolve_progress_plan(task) == ProgressPlan(3, 3)
