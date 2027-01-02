"""The tasks that multiplex qubits say so to the scheduler, which then batches each MUX."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from qdash.plugin_sdk import BatchCapability
from qdash.workflow.planning.lowering import task_spec_from_base_task
from qdash_qubex.tasks.cw.check_control_amplitude import CheckControlAmplitude
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron import CheckAdaptiveChevron

if TYPE_CHECKING:
    from qdash_qubex.tasks.base import QubexTask


TASKS = (CheckQubitSpectroscopy, CheckControlAmplitude, CheckAdaptiveChevron)


@pytest.mark.parametrize("task_cls", TASKS)
def test_a_multiplexed_call_takes_every_qubit_of_a_mux(task_cls: type[QubexTask]) -> None:
    assert "multiplex_qubits" in task_cls.run_spec

    runner = task_cls({}).batch_runner

    assert runner is not None
    assert runner.batch_spec.target_kind == "one_qubit"
    assert runner.batch_spec.max_targets == 16


@pytest.mark.parametrize(("backend_bound", "expected"), [(4, 4), (16, 16), (64, 16)])
@pytest.mark.parametrize("task_cls", TASKS)
def test_the_tighter_of_the_task_s_and_the_backend_s_bounds_holds(
    task_cls: type[QubexTask], backend_bound: int, expected: int
) -> None:
    capability = BatchCapability(max_one_qubit_batch=backend_bound)

    spec = task_spec_from_base_task(task_cls, batch_capability=capability)

    assert spec.max_batch_size == expected
