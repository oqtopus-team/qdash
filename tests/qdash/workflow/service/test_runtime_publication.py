"""Tests for publishing an owned Execution: params YAML sync and calib_data reconstruction."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from qdash.plugin_sdk import ParamsUpdater, VerifiedParamsUpdater
from qdash.workflow.service._internal.runtime.publication import (
    PublicationContext,
    merge_task_result_calib_data_before_push,
    sync_backend_params_before_push,
)
from qdash.workflow.service.github import GitHubPushConfig
from qdash_qubex.config.params_updater import resolve_param_yaml_file_names
from tests.qdash.workflow.service.test_calib_session import MockExecutionRecord


def _context(
    record: Any,
    *,
    push_config: GitHubPushConfig | None = None,
    execution_id: str | None = None,
) -> PublicationContext:
    backend = MagicMock()
    # The mock serves as each of its own capabilities, so tests patch its params updater.
    backend.get_capability.side_effect = lambda _capability_type: backend
    return PublicationContext(
        record=record,
        backend=backend,
        chip_id="chip_1",
        project_id="test_project",
        execution_id=execution_id,
        push_config=push_config or GitHubPushConfig(),
        github_integration=None,
    )


class _VerifiedUpdater:
    """The part of a ``VerifiedParamsUpdater`` publication uses, with the Qubex file mapping."""

    def target_files(self, params):
        return resolve_param_yaml_file_names(params)

    def apply(self, qid, params, record):
        raise AssertionError("publication never applies a candidate")

    def verify(self, qid, params):
        raise AssertionError("publication never verifies a candidate")

    def rollback(self, record):
        raise AssertionError("publication never rolls back")


def test_sync_backend_params_filters_configured_push_files_to_touched_files(monkeypatch):
    """Only configured params files touched by this calibration should be batch-pushed."""

    class FakeUpdater:
        def update(self, qid, params):
            assert qid == "0"
            assert params == {"t1": {"value": 12.0}}
            return {"t1.yaml"}

    record = MockExecutionRecord()
    record.calib_data.qubit = {"0": {"t1": {"value": 12.0}}}
    context = _context(
        record, push_config=GitHubPushConfig(params_file_names=["t1.yaml", "t2_echo.yaml"])
    )
    monkeypatch.setattr(
        context.backend, "create_params_updater", lambda _chip_id=None: FakeUpdater()
    )
    logger = MagicMock()

    push_config = sync_backend_params_before_push(context, logger)

    assert push_config.params_file_names == ["t1.yaml"]
    # Pipeline steps share the runtime's push config, so it must keep the full allowlist.
    assert context.push_config.params_file_names == ["t1.yaml", "t2_echo.yaml"]
    logger.info.assert_called_once()


def test_sync_backend_params_needs_only_a_minimal_updater(monkeypatch):
    """An updater with only ``update`` is synced, and a failing qubit does not stop the rest."""

    class MinimalUpdater:
        def __init__(self) -> None:
            self.updated: list[str] = []

        def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
            if qid == "0":
                raise OSError("read-only")
            self.updated.append(qid)
            return {f"{name}.yaml" for name in output_parameters}

    updater = MinimalUpdater()
    assert isinstance(updater, ParamsUpdater)
    assert not isinstance(updater, VerifiedParamsUpdater)
    record = MockExecutionRecord()
    record.calib_data.qubit = {"0": {"t2_echo": {"value": 9.0}}, "1": {"t1": {"value": 12.0}}}
    context = _context(
        record, push_config=GitHubPushConfig(params_file_names=["t1.yaml", "t2_echo.yaml"])
    )
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: updater)
    logger = MagicMock()

    push_config = sync_backend_params_before_push(context, logger)

    assert updater.updated == ["1"]
    assert push_config.params_file_names == ["t1.yaml"]
    logger.warning.assert_called_once()


def test_sync_backend_params_does_not_narrow_later_pipeline_steps(monkeypatch):
    """A step that touches no params must not empty the allowlist for later steps."""

    class FakeUpdater:
        def update(self, qid, params):
            return {"capture_delay.yaml"} if params else set()

    record = MockExecutionRecord()
    context = _context(
        record,
        push_config=GitHubPushConfig(params_file_names=["capture_delay.yaml", "t1.yaml"]),
    )
    monkeypatch.setattr(
        context.backend, "create_params_updater", lambda _chip_id=None: FakeUpdater()
    )

    # Step 1 (ConfigureAll) updates no params.
    record.calib_data.qubit = {}
    first = sync_backend_params_before_push(context, MagicMock())
    # Step 2 (CorrectCaptureDelay) updates the capture delay.
    record.calib_data.qubit = {"0": {"capture_delay": {"value": 8}}}
    second = sync_backend_params_before_push(context, MagicMock())

    assert first.params_file_names == []
    assert second.params_file_names == ["capture_delay.yaml"]


def test_sync_backend_params_keeps_touched_files_when_already_updated(monkeypatch):
    """Task-time params updates should still be batch-pushed on finish."""

    class FakeUpdater(_VerifiedUpdater):
        def update(self, qid, params):
            assert qid == "0"
            assert params == {"t1": {"value": 12.0}}
            return set()

    record = MockExecutionRecord()
    record.calib_data.qubit = {"0": {"t1": {"value": 12.0}}}
    context = _context(
        record, push_config=GitHubPushConfig(params_file_names=["t1.yaml", "t2_echo.yaml"])
    )
    monkeypatch.setattr(
        context.backend, "create_params_updater", lambda _chip_id=None: FakeUpdater()
    )
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {
                    "t1": "t1.yaml",
                    "t2_echo": "t2_echo.yaml",
                },
            },
        },
    )
    logger = MagicMock()

    push_config = sync_backend_params_before_push(context, logger)

    assert push_config.params_file_names == ["t1.yaml"]
    # Pipeline steps share the runtime's push config, so it must keep the full allowlist.
    assert context.push_config.params_file_names == ["t1.yaml", "t2_echo.yaml"]
    logger.info.assert_called_once()


def test_sync_backend_params_pushes_publish_target_files(monkeypatch):
    """A publish-only YAML file (control_frequency_fh.yaml) stays in the push."""
    from qdash.plugin_sdk import ParameterModel
    from qdash.workflow.execution.task.state import TaskState

    state = TaskState(qids=["0"])
    state.put_output_parameters(
        "CheckAdaptiveFHChevron",
        {"fh_frequency": ParameterModel(value=4.2, unit="GHz")},
        "qubit",
        "0",
        publish_targets={"fh_frequency": ("fh_frequency", "control_frequency_fh")},
    )

    class FakeUpdater(_VerifiedUpdater):
        def update(self, qid, params):
            assert set(params) == {"fh_frequency", "control_frequency_fh"}
            return set()

    record = MockExecutionRecord()
    record.calib_data = state.calib_data
    context = _context(
        record,
        push_config=GitHubPushConfig(params_file_names=["control_frequency_fh.yaml", "t1.yaml"]),
    )
    monkeypatch.setattr(
        context.backend, "create_params_updater", lambda _chip_id=None: FakeUpdater()
    )
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {
                    "control_frequency_fh": "control_frequency_fh.yaml",
                    "t1": "t1.yaml",
                },
            },
        },
    )

    push_config = sync_backend_params_before_push(context, MagicMock())

    assert push_config.params_file_names == ["control_frequency_fh.yaml"]


def test_merge_task_result_calib_data_before_push_loads_completed_outputs(monkeypatch):
    """Owner runtimes rebuild calib_data from isolated child task results."""
    from qdash.plugin_sdk import ParameterModel, TaskTypes

    class FakeFinder:
        def sort(self, sort):
            return self

        def run(self):
            return [
                MagicMock(
                    qid="0",
                    task_type=TaskTypes.QUBIT,
                    task_id="task-1",
                    output_parameters={
                        "control_amplitude": {
                            "value": 0.25,
                            "database_updated": True,
                        },
                        "fh_frequency": {
                            "value": 4.25,
                            "database_updated": True,
                            "database_updates": [
                                {
                                    "parameter_name": "fh_frequency",
                                    "updated_value": 4.25,
                                    "updated": True,
                                },
                                {
                                    "parameter_name": "control_frequency_fh",
                                    "updated_value": 4.2,
                                    "updated": True,
                                },
                                {
                                    "parameter_name": "not_written",
                                    "updated_value": 4.25,
                                    "updated": False,
                                },
                            ],
                        },
                        "not_written_only": {
                            "value": 1.0,
                            "database_updated": True,
                            "database_updates": [
                                {
                                    "parameter_name": "not_written_only",
                                    "updated_value": 1.0,
                                    "updated": False,
                                }
                            ],
                        },
                        "measurement_only": {
                            "value": 0.75,
                            "database_updated": False,
                        },
                    },
                )
            ]

    monkeypatch.setattr(
        "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find",
        lambda query: FakeFinder(),
    )
    record = MockExecutionRecord()

    merge_task_result_calib_data_before_push(_context(record, execution_id="exec-1"), MagicMock())

    merged = record.calib_data.qubit["0"]["control_amplitude"]
    assert isinstance(merged, ParameterModel)
    assert merged.value == 0.25
    # Published destinations are keyed by their database names so the YAML
    # push sees control_frequency_fh.yaml even though the output is fh_frequency.
    qubit_data = record.calib_data.qubit["0"]
    assert qubit_data["fh_frequency"].value == 4.25
    assert qubit_data["control_frequency_fh"].value == 4.2
    assert qubit_data["control_frequency_fh"].parameter_name == "control_frequency_fh"
    assert "not_written" not in qubit_data
    assert "not_written_only" not in qubit_data
    assert "measurement_only" not in qubit_data


@pytest.mark.parametrize("execution_id", [None, ""])
def test_merge_task_result_calib_data_skips_without_execution_id(monkeypatch, execution_id):
    """An unset or empty execution id must never query task result history."""
    find = MagicMock()
    monkeypatch.setattr(
        "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find", find
    )

    merge_task_result_calib_data_before_push(
        _context(MockExecutionRecord(), execution_id=execution_id), MagicMock()
    )

    find.assert_not_called()


def test_merge_task_result_calib_data_drops_replaced_publish_targets(monkeypatch):
    """History reconstruction keeps the latest owner of each published name."""
    from qdash.plugin_sdk import ParameterModel, TaskTypes

    def result(task_name: str, target: str, value: float):
        return SimpleNamespace(
            name=task_name,
            qid="0",
            task_type=TaskTypes.QUBIT,
            task_id=f"{task_name}-{target}",
            output_parameters={
                "measured": {
                    "value": value,
                    "database_updated": True,
                    "database_updates": [
                        {"parameter_name": target, "updated_value": value, "updated": True}
                    ],
                }
            },
        )

    class FakeFinder:
        def sort(self, sort):
            return self

        def run(self):
            return [
                SimpleNamespace(
                    name="TaskA",
                    qid="0",
                    task_type=TaskTypes.QUBIT,
                    task_id="TaskA-first",
                    output_parameters={
                        "measured": {
                            "value": 4.2,
                            "database_updated": True,
                            "database_updates": [
                                {
                                    "parameter_name": "old_alias",
                                    "updated_value": 4.2,
                                    "updated": True,
                                },
                                {
                                    "parameter_name": "shared_alias",
                                    "updated_value": 4.2,
                                    "updated": True,
                                },
                            ],
                        }
                    },
                ),
                result("TaskB", "shared_alias", 5.0),
                result("TaskA", "new_alias", 4.3),
            ]

    monkeypatch.setattr(
        "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find",
        lambda query: FakeFinder(),
    )
    record = MockExecutionRecord()
    record.calib_data.qubit["0"] = {
        "old_alias": ParameterModel(value=4.2),
        "shared_alias": ParameterModel(value=5.0),
    }

    merge_task_result_calib_data_before_push(_context(record, execution_id="exec-1"), MagicMock())

    calib = record.calib_data.qubit["0"]
    assert set(calib) == {"shared_alias", "new_alias"}
    assert calib["shared_alias"].value == 5.0
    assert calib["new_alias"].value == 4.3


class _SyncedParams:
    """Params updater that records what each qid would write to YAML."""

    def __init__(self) -> None:
        self.updates: dict[str, dict[str, Any]] = {}

    def update(self, qid, params):
        self.updates[qid] = dict(params)
        return {f"{name}.yaml" for name in params}


def _history_with_completed(monkeypatch, docs: list[Any] | Exception) -> None:
    class FakeHistory:
        def list_by_execution(self, **_kwargs):
            if isinstance(docs, Exception):
                raise docs
            return docs

    monkeypatch.setattr(
        "qdash.repository.task_result_history.MongoTaskResultHistoryRepository", FakeHistory
    )


def test_sync_skips_values_no_completed_task_wrote_to_the_database(monkeypatch):
    """Failed, rejected, and staged values left in calib_data never reach the YAML files."""
    from qdash.plugin_sdk import ParameterModel, TaskTypes

    def produced(value: float, task_id: str, execution_id: str = "exec-1") -> ParameterModel:
        return ParameterModel(value=value, execution_id=execution_id, task_id=task_id)

    _history_with_completed(
        monkeypatch,
        [
            SimpleNamespace(
                name="CheckT1",
                qid="0",
                task_type=TaskTypes.QUBIT,
                task_id="task-ok",
                output_parameters={"t1": {"value": 30.0, "database_updated": True}},
            ),
            SimpleNamespace(
                name="CheckStaged",
                qid="0",
                task_type=TaskTypes.QUBIT,
                task_id="task-staged",
                output_parameters={"t2_echo": {"value": 9.0, "database_updated": False}},
            ),
        ],
    )
    record = MockExecutionRecord()
    record.calib_data.qubit = {
        "0": {
            "t1": produced(30.0, "task-ok"),
            "t2_echo": produced(9.0, "task-staged"),
            "qubit_frequency": produced(6.5, "task-failed"),
            "readout_frequency": produced(5.9, "task-old", execution_id="exec-0"),
            "capture_delay": {"value": 8},
        }
    }
    updater = _SyncedParams()
    context = _context(record, execution_id="exec-1")
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: updater)

    sync_backend_params_before_push(context, MagicMock())

    assert set(updater.updates["0"]) == {"t1", "readout_frequency", "capture_delay"}


def test_sync_withholds_this_executions_values_when_history_is_unreadable(monkeypatch):
    from qdash.plugin_sdk import ParameterModel

    _history_with_completed(monkeypatch, RuntimeError("database down"))
    record = MockExecutionRecord()
    record.calib_data.qubit = {
        "0": {
            "t1": ParameterModel(value=30.0, execution_id="exec-1", task_id="task-1"),
            "capture_delay": {"value": 8},
        }
    }
    updater = _SyncedParams()
    context = _context(record, execution_id="exec-1")
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: updater)

    sync_backend_params_before_push(context, MagicMock())

    assert updater.updates == {"0": {"capture_delay": {"value": 8}}}
