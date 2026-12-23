"""Output values are judged by one rule at every trust boundary, and once per postprocess."""

import math
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock

import pytest

from qdash.plugin_sdk import OutputParameterModel, OutputParameterSpec, ParameterModel
from qdash.workflow.engine.task.backend_saver import BackendSaver
from qdash.workflow.engine.task.postprocess_policy import validate_output_parameters
from qdash.workflow.engine.task.result_processor import (
    OutputValueValidationError,
    TaskResultProcessor,
    invalid_measured_field,
)

if TYPE_CHECKING:
    from qdash.workflow.engine.task.state_manager import TaskStateManager
    from qdash.workflow.engine.task.types import TaskProtocol

# Strings never survive ParameterModel validation; they reach a later boundary only
# when a model is changed or copied without validation, which model_construct mimics.
INVALID = [True, False, math.nan, math.inf, -math.inf, "NaN", "inf", "1e9999", "0.5"]
VALID = [None, 0, 0.0, -1.5, 5.25]


class _Task:
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    def __init__(self) -> None:
        self.attached: list[str] = []

    @staticmethod
    def get_name() -> str:
        return "CheckProbe"

    @staticmethod
    def get_task_type() -> str:
        return "qubit"

    def attach_task_id(self, task_id: str) -> dict[str, OutputParameterModel]:
        self.attached.append(task_id)
        return {}


def _unvalidated(field: str, item: object) -> ParameterModel:
    fields: dict[str, Any] = {"value": 1.0, "error": None, field: item}
    return ParameterModel.model_construct(**fields)


@pytest.mark.parametrize("field", ["value", "error"])
@pytest.mark.parametrize("item", INVALID, ids=repr)
def test_both_boundaries_refuse_the_same_values(field: str, item: object) -> None:
    parameter = _unvalidated(field, item)

    assert invalid_measured_field(parameter.value, parameter.error) == (field, item)
    with pytest.raises(OutputValueValidationError, match=f"Output {field} is not a finite"):
        TaskResultProcessor().validate_output_values({"f": parameter}, "CheckProbe")
    for stored in (parameter, {"value": parameter.value, "error": parameter.error}):
        with pytest.raises(ValueError, match=f"Refusing to publish CheckProbe.f: its {field}"):
            BackendSaver._build_persistence_plan(cast("TaskProtocol", _Task()), {"f": stored})


@pytest.mark.parametrize("item", VALID, ids=repr)
def test_both_boundaries_accept_finite_and_missing_values(item: float | None) -> None:
    parameter = ParameterModel(value=item, error=item)

    assert invalid_measured_field(parameter.value, parameter.error) is None
    assert TaskResultProcessor().validate_output_values({"f": parameter}, "CheckProbe") is True
    plan = BackendSaver._build_persistence_plan(cast("TaskProtocol", _Task()), {"f": parameter})
    assert plan.persisted_parameters == {"f": parameter}


def _spied_processor(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TaskResultProcessor, MagicMock, MagicMock]:
    processor = TaskResultProcessor()
    values = MagicMock(wraps=processor.validate_output_values)
    fidelity = MagicMock(wraps=processor.validate_fidelity)
    monkeypatch.setattr(processor, "validate_output_values", values)
    monkeypatch.setattr(processor, "validate_fidelity", fidelity)
    return processor, values, fidelity


def _state_manager() -> MagicMock:
    state_manager = MagicMock()
    state_manager.get_task.return_value.task_id = "task-42"
    return state_manager


def test_postprocess_validates_outputs_exactly_once(monkeypatch: pytest.MonkeyPatch) -> None:
    processor, values, fidelity = _spied_processor(monkeypatch)
    task = _Task()
    outputs = {"f": OutputParameterModel(value=5.0)}

    validated = validate_output_parameters(
        state_manager=cast("TaskStateManager", _state_manager()),
        result_processor=processor,
        execution_id="exec-1",
        task=cast("TaskProtocol", task),
        output_parameters=outputs,
        qid="0",
    )

    values.assert_called_once()
    fidelity.assert_called_once()
    assert task.attached == ["task-42"]
    assert validated.parameters["f"].execution_id == "exec-1"
    assert validated.parameters["f"].task_id == "task-42"


def test_postprocess_rejection_touches_no_task_state(monkeypatch: pytest.MonkeyPatch) -> None:
    processor, values, fidelity = _spied_processor(monkeypatch)
    state_manager = _state_manager()
    task = _Task()
    output = OutputParameterModel.model_construct(value=math.nan, error=None)

    with pytest.raises(ValueError, match="Output value is not a finite number"):
        validate_output_parameters(
            state_manager=cast("TaskStateManager", state_manager),
            result_processor=processor,
            execution_id="exec-1",
            task=cast("TaskProtocol", task),
            output_parameters={"f": output},
            qid="0",
        )

    values.assert_called_once()
    fidelity.assert_not_called()
    state_manager.get_task.assert_not_called()
    assert task.attached == []
    assert output.task_id == ""
