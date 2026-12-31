"""A two-qubit step runs only on Workflow Core V2, never on the step runtime."""

from unittest.mock import MagicMock

import pytest

from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service.steps.sequence import StepContext
from qdash.workflow.service.steps.two_qubit import TwoQubit


@pytest.mark.parametrize("manual", [True, False])
def test_the_step_runtime_refuses_to_run_a_two_qubit_step(manual: bool) -> None:
    step = (
        TwoQubit(
            execution_mode="manual", rounds=[[("0", "1")]], tasks=[TaskCall(name="CheckBellState")]
        )
        if manual
        else TwoQubit(tasks=[TaskCall(name="CheckBellState")])
    )
    session = MagicMock()

    with pytest.raises(RuntimeError, match="runs on Workflow Core V2"):
        step.execute(session, MagicMock(), StepContext())

    session.record_stage_result.assert_not_called()
