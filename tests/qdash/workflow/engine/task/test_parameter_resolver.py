"""Tests for TaskParameterResolver."""

from typing import Any
from unittest.mock import MagicMock

from qdash.plugin_sdk import InputParameterModel, RunParameterModel
from qdash.workflow.engine.task.legacy_batch import resolve_batch_runner
from qdash.workflow.engine.task.parameter_resolver import TaskParameterResolver
from tests.qdash.workflow.engine.task.test_executor import MockTask


def test_snapshot_is_skipped_without_loader() -> None:
    state_manager = MagicMock()
    task = MockTask()
    task.input_parameters = {"freq": InputParameterModel(value=1.0)}

    TaskParameterResolver(state_manager).apply_snapshot_if_configured(task, "0")

    assert task.input_parameters["freq"].value == 1.0
    state_manager.get_task.assert_not_called()


def test_snapshot_values_replace_inputs_and_run_parameters() -> None:
    state_manager = MagicMock()
    loader = MagicMock()
    loader.requires_snapshot.return_value = False
    loader.get_snapshot.return_value = (
        {"freq": {"value": 5.0, "unit": "GHz"}},
        {"shots": {"value": 1024, "value_type": "int"}},
    )
    task = MockTask()

    TaskParameterResolver(state_manager, loader).apply_snapshot_if_configured(task, "0")

    assert task.input_parameters["freq"].value == 5.0
    assert task.run_parameters["shots"].value == 1024
    state_manager.put_input_parameters.assert_called_once()
    state_manager.put_run_parameters.assert_called_once()


def test_run_parameters_are_recorded_only_when_present() -> None:
    state_manager = MagicMock()
    resolver = TaskParameterResolver(state_manager)
    task = MockTask()

    assert resolver.resolve_and_record_run_parameters(task, MagicMock(), "0") == {}
    state_manager.put_run_parameters.assert_not_called()

    task.run_parameters = {"shots": RunParameterModel(value=10, value_type="int")}
    recorded = resolver.resolve_and_record_run_parameters(task, MagicMock(), "0")

    assert recorded == {"shots": task.run_parameters["shots"].model_dump()}
    state_manager.put_run_parameters.assert_called_once_with("CheckRabi", recorded, "qubit", "0")


def test_changed_run_parameters_are_re_recorded_after_run() -> None:
    state_manager = MagicMock()
    resolver = TaskParameterResolver(state_manager)
    task = MockTask()
    task.run_parameters = {"shots": RunParameterModel(value=10, value_type="int")}
    initial = resolver.resolve_and_record_run_parameters(task, MagicMock(), "0")
    state_manager.reset_mock()

    resolver.record_changed_run_parameters(task, "0", initial)
    state_manager.put_run_parameters.assert_not_called()

    task.run_parameters["shots"].value = 20
    resolver.record_changed_run_parameters(task, "0", initial)
    state_manager.put_run_parameters.assert_called_once()


class _WidenedSweepTask(MockTask):
    """A batch task whose run widened qid 4's sweep only."""

    def post_batch_run_parameters(self, qid: str) -> dict[str, RunParameterModel] | None:
        if qid != "4":
            return None
        return {"frequency_range": RunParameterModel(value=(3.0, 5.75, 0.005), value_type="tuple")}


def test_post_batch_run_parameters_re_record_only_the_returned_qids() -> None:
    state_manager = MagicMock()

    task = _WidenedSweepTask()
    TaskParameterResolver(state_manager).record_post_batch_run_parameters(
        task, resolve_batch_runner(task), ["0", "4"]
    )

    state_manager.put_run_parameters.assert_called_once()
    name, recorded, task_type, qid = state_manager.put_run_parameters.call_args.args
    assert (name, task_type, qid) == ("CheckRabi", "qubit", "4")
    assert recorded["frequency_range"]["value"] == (3.0, 5.75, 0.005)


def test_post_batch_run_parameters_skip_tasks_without_the_hook() -> None:
    state_manager = MagicMock()

    task = MockTask()
    TaskParameterResolver(state_manager).record_post_batch_run_parameters(
        task, resolve_batch_runner(task), ["0", "4"]
    )

    state_manager.put_run_parameters.assert_not_called()


def test_an_empty_required_snapshot_replaces_the_previous_qids_inputs() -> None:
    """A batch applies each qid's snapshot in turn; an empty one must not inherit the last."""
    state_manager = MagicMock()
    loader = MagicMock()
    loader.requires_snapshot.return_value = True
    loader.get_snapshot.side_effect = [
        ({"readout_amplitude": {"value": 0.42, "task_id": "source0"}}, {}),
        ({}, {}),
    ]
    task = MockTask()
    task.input_parameters = {}
    resolver = TaskParameterResolver(state_manager, loader)

    resolver.apply_snapshot_if_configured(task, "0")
    assert task.input_parameters["readout_amplitude"].value == 0.42
    resolver.apply_snapshot_if_configured(task, "4")

    assert task.input_parameters == {}
    assert task.input_parameters_from_snapshot is True
    name, recorded, task_type, qid = state_manager.put_input_parameters.call_args.args
    assert (name, recorded, task_type, qid) == ("CheckRabi", {}, "qubit", "4")


def _shots_snapshot_loader(shots: dict[str, int | None]) -> MagicMock:
    """A required snapshot per qid; ``None`` shots record no run parameters."""
    loader = MagicMock()
    loader.requires_snapshot.return_value = True

    def snapshot(
        _name: str, qid: str, _invocation: object
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        count = shots[qid]
        runs = {} if count is None else {"shots": {"value": count, "value_type": "int"}}
        return {}, runs

    loader.get_snapshot.side_effect = snapshot
    return loader


def _replayed_shots(order: list[str], shots: dict[str, int | None]) -> dict[str, Any]:
    """Each qid's shots after its snapshot is applied, as a batch applies them in turn."""
    resolver = TaskParameterResolver(MagicMock(), _shots_snapshot_loader(shots))
    task = MockTask()
    task.run_parameters = {"shots": RunParameterModel(value=1024, value_type="int")}
    baseline = resolver.snapshot_baseline_run_parameters(task)
    replayed: dict[str, Any] = {}
    for qid in order:
        resolver.apply_snapshot_if_configured(task, qid, baseline_run_parameters=baseline)
        replayed[qid] = task.run_parameters["shots"].value
    return replayed


def test_a_qid_whose_snapshot_recorded_no_run_parameters_gets_the_tasks_own() -> None:
    shots: dict[str, int | None] = {"0": 64, "4": None}

    after_another = _replayed_shots(["0", "4"], shots)
    alone = _replayed_shots(["4"], shots)

    assert after_another == {"0": 64, "4": 1024}
    assert alone == {"4": 1024}


def test_without_a_snapshot_loader_there_is_no_baseline() -> None:
    task = MockTask()
    task.run_parameters = {"shots": RunParameterModel(value=1024, value_type="int")}

    assert TaskParameterResolver(MagicMock()).snapshot_baseline_run_parameters(task) is None
