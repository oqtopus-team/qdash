import copy
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import bson
import pytest
from pymongo.common import MAX_BSON_SIZE

from qdash.dbmodel import execution_history
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.plugin_sdk import OutputParameterModel
from qdash.workflow.engine.execution.models import ExecutionNote, StageResult
from qdash.workflow.engine.execution.state_manager import ExecutionStateManager


def test_from_dict_loads_legacy_stage_without_timestamp() -> None:
    note = ExecutionNote.from_dict(
        {"stage_results": {"missing": {"result": {"ok": True}}, "empty": {"timestamp": ""}}}
    )

    assert note.stage_results["missing"] == StageResult(result={"ok": True}, timestamp=None)
    assert note.stage_results["empty"] == StageResult(result={}, timestamp=None)


def test_from_dict_round_trips_known_and_extra_fields() -> None:
    timestamp = datetime(2026, 12, 3, tzinfo=UTC)
    data = {
        "stage_results": {"one_qubit": {"result": {"q0": "done"}, "timestamp": timestamp}},
        "github_push_results": {"params": "abc123"},
        "config_commit_id": "deadbeef",
        "custom_key": 1,
    }

    note = ExecutionNote.from_dict(data)

    assert note.extra == {"custom_key": 1}
    assert note.to_dict() == data


def test_from_dict_skips_malformed_stage_entries() -> None:
    note = ExecutionNote.from_dict({"stage_results": {"bad": "not-a-dict"}})

    assert note.stage_results == {}


def _output(value: float, task_id: str) -> dict[str, Any]:
    return OutputParameterModel(
        value=value,
        unit="GHz",
        description="Qubit frequency",
        execution_id="20261219-001",
        task_id=task_id,
    ).model_dump()


def _call(index: int, outputs: int) -> dict[str, Any]:
    task_id = str(uuid4())
    return {
        "call_id": f"call_{index}",
        "name": f"Task{index}",
        "status": "success",
        "task_id": task_id,
        "output": {f"parameter_{n}": _output(0.98 + n, task_id) for n in range(outputs)},
    }


def test_a_recorded_stage_persists_only_each_call_outputs_values() -> None:
    task_id = str(uuid4())
    in_memory = OutputParameterModel(value=4.2, unit="GHz", task_id=task_id)
    result: dict[str, Any] = {
        "Box_A": {
            "0": {
                "status": "success",
                "calls": [
                    {
                        "call_id": "rabi",
                        "name": "CheckRabi",
                        "status": "success",
                        "task_id": task_id,
                        "output": {"rabi_amplitude": _output(0.5, task_id), "f": in_memory},
                    },
                    {"call_id": "t1", "name": "CheckT1", "status": "failed", "error": "fit"},
                ],
            }
        },
        "metrics": {"output": {"kept": {"value": 1}}},
    }
    original = copy.deepcopy(result)
    note = ExecutionNote()

    note.record_stage("stage", result, datetime(2026, 12, 19, tzinfo=UTC))

    # The running workflow reads the full outputs back from the stage.
    stage = note.get_stage("stage")
    assert stage is not None
    assert stage.result == result
    assert stage.result["Box_A"]["0"]["calls"][0]["output"]["f"] == in_memory
    assert result == original
    # The persisted copy keeps only their values.
    persisted = note.to_dict()["stage_results"]["stage"]["result"]
    calls = persisted["Box_A"]["0"]["calls"]
    assert calls[0]["output"] == {"rabi_amplitude": 0.5, "f": 4.2}
    assert calls[0]["task_id"] == task_id
    assert calls[1] == original["Box_A"]["0"]["calls"][1]
    assert persisted["metrics"] == original["metrics"]


def test_a_1024_qubit_fine_tune_stage_fits_one_execution_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(execution_history, "user_id_for_username", lambda _username: "user")
    # The fine-tune step: 37 calls and 74 output parameters per qubit.
    summary = {
        "status": "success",
        "calls": [_call(index, 2) for index in range(37)],
    }
    result = {"Box_MIXED": {str(qid): copy.deepcopy(summary) for qid in range(1024)}}
    state = ExecutionStateManager(execution_id="20261219-001", chip_id="chip", project_id="p")
    state.start()

    state.note.record_stage("1q_parallel_batch", result, datetime(2026, 12, 19, tzinfo=UTC))

    stage = state.note.get_stage("1q_parallel_batch")
    assert stage is not None
    assert stage.result == result
    document = ExecutionHistoryDocument.from_execution_model(state.to_datamodel())
    size = len(bson.encode(document.to_bson(include_id=False)))
    unreduced = len(bson.encode({"result": result}))
    assert unreduced > MAX_BSON_SIZE
    assert size < 8 * 1024 * 1024


def test_custom_output_mappings_are_stored_as_they_are() -> None:
    task_id = str(uuid4())
    output = {
        "matrix": {"x": 1, "y": 2},
        "report": {"value": 7, "note": "keep me"},
        "some_list": [3, 4],
        "frequency": _output(4.2, task_id),
        "in_memory": OutputParameterModel(value=0.5, unit="a.u."),
    }
    note = ExecutionNote()

    note.record_stage("custom", {"calls": [{"output": output}]}, datetime(2026, 12, 19, tzinfo=UTC))

    persisted = note.to_dict()["stage_results"]["custom"]["result"]
    assert persisted["calls"][0]["output"] == {
        "matrix": {"x": 1, "y": 2},
        "report": {"value": 7, "note": "keep me"},
        "some_list": [3, 4],
        "frequency": 4.2,
        "in_memory": 0.5,
    }
