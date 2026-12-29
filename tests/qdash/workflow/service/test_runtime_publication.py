"""Tests for publishing an owned Execution: params YAML sync and calib_data reconstruction."""

from __future__ import annotations

import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.plugin_sdk import ParamsUpdater, VerifiedParamsUpdater
from qdash.repository.backend_apply_lease import (
    BACKEND_APPLY_LEASE_TTL,
    BackendApplyLeaseLostError,
    HeldBackendResources,
    LeaseHolder,
    MongoBackendApplyLeaseStore,
    ResourceClaim,
)
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
)
from qdash.workflow.service._internal.runtime import params_sync, publication
from qdash.workflow.service._internal.runtime.publication import (
    PublicationContext,
    merge_task_result_calib_data_before_push,
    push_to_github_if_configured,
    sync_backend_params_before_push,
)
from qdash.workflow.service.github import ConfigFileType, GitHubIntegration, GitHubPushConfig
from qdash_qubex.config.params_updater import resolve_param_yaml_file_names
from tests.qdash.workflow.service.test_calib_session import MockExecutionRecord


class _Leases(HeldBackendResources):
    """Leases that count renewals and are lost once ``valid`` of them were made."""

    def __init__(self, valid: int | None = None) -> None:
        super().__init__(MagicMock(), LeaseHolder("test", "a test"), BACKEND_APPLY_LEASE_TTL)
        self.valid = valid
        self.renewals = 0

    @override
    def renew(self) -> None:
        self.renewals += 1
        if self.valid is not None and self.renewals > self.valid:
            raise BackendApplyLeaseLostError("chip:chip_1")


def _sync(
    context: PublicationContext, logger: Any, leases: _Leases | None = None
) -> GitHubPushConfig:
    """The push configuration after a sync under ``leases``."""
    return sync_backend_params_before_push(context, logger, leases or _Leases()).push_config


def _target(qid: str) -> CalibrationTarget:
    return CalibrationTarget("test_project", "chip_1", qid, "qubit")


def _stored(data: dict[str, dict[str, Any]]) -> InMemoryCalibrationStateStore:
    """The calibration database holding ``data`` per qid."""
    store = InMemoryCalibrationStateStore()
    for qid, parameters in data.items():
        store.seed(_target(qid), parameters)
    return store


def _context(
    record: Any,
    *,
    stored: dict[str, dict[str, Any]] | None = None,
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
        calibration_state=_stored(stored or {}),
    )


class _VerifiedUpdater:
    """A ``VerifiedParamsUpdater`` whose files already hold every value, in Qubex's mapping."""

    def target_files(self, params):
        return resolve_param_yaml_file_names(params)

    def apply(self, qid, params, record):
        raise AssertionError("publication never applies a candidate")

    def verify(self, qid, params):
        return resolve_param_yaml_file_names(params)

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
        record,
        stored=record.calib_data.qubit,
        push_config=GitHubPushConfig(params_file_names=["t1.yaml", "t2_echo.yaml"]),
    )
    monkeypatch.setattr(
        context.backend, "create_params_updater", lambda _chip_id=None: FakeUpdater()
    )
    logger = MagicMock()

    push_config = _sync(context, logger)

    assert push_config.params_file_names == ["t1.yaml"]
    # Pipeline steps share the runtime's push config, so it must keep the full allowlist.
    assert context.push_config.params_file_names == ["t1.yaml", "t2_echo.yaml"]
    logger.info.assert_called_once()


def test_sync_backend_params_needs_only_a_minimal_updater(monkeypatch):
    """One that cannot name its files is synced, but a failure withholds every params file."""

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
        record,
        stored=record.calib_data.qubit,
        push_config=GitHubPushConfig(params_file_names=["t1.yaml", "t2_echo.yaml"]),
    )
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: updater)
    logger = MagicMock()

    push_config = _sync(context, logger)

    assert updater.updated == ["1"]
    assert push_config.file_types == [ConfigFileType.CALIB_NOTE]
    logger.warning.assert_called_once()


def test_sync_backend_params_does_not_narrow_later_pipeline_steps(monkeypatch):
    """A step that touches no params must not empty the allowlist for later steps."""

    class FakeUpdater:
        def update(self, qid, params):
            return {"capture_delay.yaml"} if params else set()

    record = MockExecutionRecord()
    context = _context(
        record,
        stored={"0": {"capture_delay": {"value": 8}}},
        push_config=GitHubPushConfig(params_file_names=["capture_delay.yaml", "t1.yaml"]),
    )
    monkeypatch.setattr(
        context.backend, "create_params_updater", lambda _chip_id=None: FakeUpdater()
    )

    # Step 1 (ConfigureAll) updates no params.
    record.calib_data.qubit = {}
    first = _sync(context, MagicMock())
    # Step 2 (CorrectCaptureDelay) updates the capture delay.
    record.calib_data.qubit = {"0": {"capture_delay": {"value": 8}}}
    second = _sync(context, MagicMock())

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
        record,
        stored=record.calib_data.qubit,
        push_config=GitHubPushConfig(params_file_names=["t1.yaml", "t2_echo.yaml"]),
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

    push_config = _sync(context, logger)

    assert push_config.params_file_names == ["t1.yaml"]
    # Pipeline steps share the runtime's push config, so it must keep the full allowlist.
    assert context.push_config.params_file_names == ["t1.yaml", "t2_echo.yaml"]
    logger.info.assert_called_once()


def test_sync_backend_params_pushes_publish_target_files(monkeypatch):
    """A publish-only YAML file (control_frequency_fh.yaml) stays in the push."""
    from qdash.plugin_sdk import ParameterModel
    from qdash.workflow.engine.task.state import TaskState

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
        stored={
            "0": {"fh_frequency": {"value": 4.2}, "control_frequency_fh": {"value": 4.2}},
        },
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

    push_config = _sync(context, MagicMock())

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
    # The database also holds what the staged and failed tasks measured before.
    stored = {name: {"value": 1.0} for name in record.calib_data.qubit["0"]}
    context = _context(record, stored={"0": stored}, execution_id="exec-1")
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: updater)

    _sync(context, MagicMock())

    assert set(updater.updates["0"]) == {"t1", "readout_frequency", "capture_delay"}


@pytest.mark.parametrize("files", [None, ["t1.yaml"]], ids=["every file", "allowlist"])
def test_an_unreadable_task_history_withholds_every_params_file(monkeypatch, files):
    """It is unknown what the execution published, so no file is known to be current."""
    from qdash.plugin_sdk import ParameterModel

    _history_with_completed(monkeypatch, RuntimeError("database down"))
    record = MockExecutionRecord()
    record.calib_data.qubit = {
        "0": {"t1": ParameterModel(value=30.0, execution_id="exec-1", task_id="task-1")}
    }
    updater = _SyncedParams()
    context = _context(
        record,
        stored={"0": {"t1": {"value": 30.0}}},
        push_config=GitHubPushConfig(params_file_names=files),
        execution_id="exec-1",
    )
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: updater)

    result = sync_backend_params_before_push(context, MagicMock(), _Leases())

    assert result.push_config.file_types == [ConfigFileType.CALIB_NOTE]
    assert result.problem is not None
    assert "task results of execution exec-1 could not be read" in result.problem
    assert updater.updates == {}


@pytest.mark.parametrize("missing", ["backend", "updater"])
def test_an_unreadable_task_history_withholds_params_files_without_an_updater(monkeypatch, missing):
    _history_with_completed(monkeypatch, RuntimeError("database down"))
    context = _context(MockExecutionRecord(), execution_id="exec-1")
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: None)
    if missing == "backend":
        context = replace(context, backend=None)

    result = sync_backend_params_before_push(context, MagicMock(), _Leases())

    assert result.push_config.file_types == [ConfigFileType.CALIB_NOTE]
    assert "could not be read" in str(result.problem)


def _write(store: InMemoryCalibrationStateStore, qid: str, name: str, value: float) -> None:
    store.apply_parameters(
        _target(qid),
        {name: {"value": value}},
        CalibrationWriteOptions(username="bob", source="manual"),
    )


@pytest.fixture
def no_waiting(monkeypatch):
    monkeypatch.setattr(params_sync, "_SETTLE_SECONDS", 0.0)


class _Files(_VerifiedUpdater):
    """A verified updater that keeps one file per parameter and can run ``on_update`` first."""

    def __init__(self, on_update=lambda _qid: None) -> None:
        self.held: dict[tuple[str, str], float] = {}
        self.on_update = on_update

    @override
    def target_files(self, params):
        return {f"{name}.yaml" for name in params}

    def update(self, qid, params):
        self.on_update(qid)
        self.held |= {(qid, name): item["value"] for name, item in params.items()}
        return self.target_files(params)

    @override
    def verify(self, qid, params):
        for name, item in params.items():
            if self.held.get((qid, name)) != item["value"]:
                raise ValueError(f"{name} is outdated")
        return self.target_files(params)


T1_AND_T2 = ["t1.yaml", "t2_echo.yaml"]


def _sync_context(monkeypatch, updater, published, *, stored=None, files=T1_AND_T2):
    record = MockExecutionRecord()
    record.calib_data.qubit = published
    context = _context(
        record,
        stored=published if stored is None else stored,
        push_config=GitHubPushConfig(params_file_names=files),
    )
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: updater)
    return context


def _store_of(context: PublicationContext) -> InMemoryCalibrationStateStore:
    assert isinstance(context.calibration_state, InMemoryCalibrationStateStore)
    return context.calibration_state


def test_sync_writes_the_newer_stored_value_not_the_one_this_execution_measured(monkeypatch):
    """A manual edit or a later run committed after the measurement wins."""
    updater = _Files()
    context = _sync_context(
        monkeypatch,
        updater,
        {"0": {"t1": {"value": 12.0}}},
        stored={"0": {"t1": {"value": 15.0}, "other": {"value": 7.0}}},
    )

    assert _sync(context, MagicMock()).params_file_names == ["t1.yaml"]
    assert updater.held == {("0", "t1"): 15.0}


def test_a_deleted_parameter_withholds_its_file(monkeypatch):
    """Its file still holds the deleted value."""
    context = _sync_context(
        monkeypatch,
        _Files(),
        {"0": {"t1": {"value": 1.0}, "t2_echo": {"value": 2.0}}},
        stored={"0": {"t2_echo": {"value": 2.0}}},
    )

    result = sync_backend_params_before_push(context, MagicMock(), _Leases())

    assert result.push_config.params_file_names == ["t2_echo.yaml"]
    assert result.problem is not None
    assert "t1 of qubit 0: the calibration database no longer holds it" in result.problem


def test_a_parameter_deleted_during_the_sync_withholds_its_file(monkeypatch):
    published = {"0": {"t1": {"value": 1.0}}, "1": {"t2_echo": {"value": 2.0}}}

    def delete_t1(qid):
        if qid == "1":
            _store_of(context).delete_parameter(
                _target("0"), "t1", CalibrationWriteOptions(username="bob", source="manual")
            )

    context = _sync_context(monkeypatch, _Files(delete_t1), published)

    assert _sync(context, MagicMock()).params_file_names == ["t2_echo.yaml"]


def test_a_failed_export_withholds_only_the_files_it_affects(monkeypatch):
    def fail(qid):
        if qid == "0":
            raise OSError("read-only")

    context = _sync_context(
        monkeypatch,
        _Files(fail),
        {"0": {"t1": {"value": 1.0}}, "1": {"t1": {"value": 3.0}, "t2_echo": {"value": 2.0}}},
    )

    assert _sync(context, MagicMock()).params_file_names == ["t2_echo.yaml"]


@pytest.mark.parametrize(
    ("value", "pushed", "held"),
    [(0, T1_AND_T2, 0), (0.0, T1_AND_T2, 0.0), (None, ["t2_echo.yaml"], 99.0)],
)
def test_a_missing_value_withholds_its_file_and_a_measured_zero_does_not(
    monkeypatch, value, pushed, held
):
    """``None`` is never written, so the file still holds the value before it."""
    updater = _Files()
    updater.held = {("0", "t1"): 99.0}
    context = _sync_context(
        monkeypatch, updater, {"0": {"t1": {"value": value}, "t2_echo": {"value": 2.0}}}
    )

    result = sync_backend_params_before_push(context, MagicMock(), _Leases())

    assert result.push_config.params_file_names == pushed
    assert updater.held["0", "t1"] == held
    assert (result.problem is None) is (value is not None)


def test_a_missing_value_in_no_file_withholds_nothing(monkeypatch):
    class Unmapped(_Files):
        @override
        def target_files(self, params):
            return super().target_files({n: item for n, item in params.items() if n != "fit"})

    context = _sync_context(
        monkeypatch, Unmapped(), {"0": {"t1": {"value": 1.0}, "fit": {"value": None}}}
    )

    result = sync_backend_params_before_push(context, MagicMock(), _Leases())

    assert result.push_config.params_file_names == ["t1.yaml"]
    assert result.problem is None


def test_a_missing_value_withholds_every_file_of_an_exporter_that_cannot_name_them(monkeypatch):
    context = _sync_context(
        monkeypatch, _SyncedParams(), {"0": {"t1": {"value": None}, "t2_echo": {"value": 2.0}}}
    )

    assert _sync(context, MagicMock()).file_types == [ConfigFileType.CALIB_NOTE]


def test_a_problem_withholds_every_params_file_without_an_allowlist(monkeypatch):
    context = _sync_context(
        monkeypatch,
        _Files(),
        {"0": {"t1": {"value": 1.0}, "t2_echo": {"value": 2.0}}},
        stored={"0": {"t2_echo": {"value": 2.0}}},
        files=None,
    )

    assert _sync(context, MagicMock()).file_types == [ConfigFileType.CALIB_NOTE]


def test_an_unreadable_database_withholds_the_files(monkeypatch):
    context = _sync_context(monkeypatch, _Files(), {"0": {"t1": {"value": 1.0}}})
    monkeypatch.setattr(
        context.calibration_state, "read_state", MagicMock(side_effect=OSError("down"))
    )

    result = sync_backend_params_before_push(context, MagicMock(), _Leases())

    assert result.push_config.params_file_names == []
    assert "could not be read" in str(result.problem)


def test_sync_follows_a_value_committed_while_another_qubit_is_written(monkeypatch):
    writes: list[str] = []

    def commit(qid):
        writes.append(qid)
        if writes == ["0", "1"]:
            _write(_store_of(context), "0", "t1", 9.0)
            _write(_store_of(context), "1", "unrelated", 5.0)

    updater = _Files(commit)
    context = _sync_context(
        monkeypatch, updater, {"0": {"t1": {"value": 1.0}}, "1": {"t1": {"value": 2.0}}}
    )

    assert _sync(context, MagicMock()).params_file_names == ["t1.yaml"]
    # Qubit 1 changed only in a parameter this execution did not publish.
    assert writes == ["0", "1", "0"]
    assert updater.held == {("0", "t1"): 9.0, ("1", "t1"): 2.0}


def test_a_value_that_never_stops_changing_withholds_its_file(monkeypatch):
    writes: list[str] = []

    def commit(qid):
        writes.append(qid)
        _write(_store_of(context), "0", "t1", len(writes) * 10.0)

    context = _sync_context(monkeypatch, _Files(commit), {"0": {"t1": {"value": 1.0}}})

    result = sync_backend_params_before_push(context, MagicMock(), _Leases())

    assert len(writes) == 3
    assert result.push_config.params_file_names == []
    assert "it kept changing" in str(result.problem)


def test_a_lost_lease_ends_the_sync_before_the_next_qubit(monkeypatch):
    updater = _Files()
    context = _sync_context(
        monkeypatch, updater, {"0": {"t1": {"value": 1.0}}, "1": {"t1": {"value": 2.0}}}
    )

    with pytest.raises(BackendApplyLeaseLostError):
        _sync(context, MagicMock(), _Leases(valid=1))

    assert updater.held == {("0", "t1"): 1.0}


def test_a_pending_value_that_rolls_back_is_never_published(monkeypatch, no_waiting):
    """A write is visible before its history snapshot; the sync waits for the outcome."""
    context = _sync_context(monkeypatch, updater := _Files(), {"0": {"t1": {"value": 1.0}}})
    store = _store_of(context)
    synced: list[Any] = []

    def sync_then_fail(*_args: Any) -> None:
        # The snapshot of the rolled-back state fails here a second time.
        if not synced:
            synced.append(sync_backend_params_before_push(context, MagicMock(), _Leases()))
        raise RuntimeError("history failed")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_record_history", sync_then_fail)
        with pytest.raises(RuntimeError, match="history failed"):
            _write(store, "0", "t1", 9.0)

    assert synced[0].push_config.params_file_names == []
    assert "has not settled" in synced[0].problem
    assert updater.held == {}

    assert _sync(context, MagicMock()).params_file_names == ["t1.yaml"]
    assert updater.held == {("0", "t1"): 1.0}


def test_a_pending_value_is_published_once_it_settles(monkeypatch):
    context = _sync_context(monkeypatch, updater := _Files(), {"0": {"t1": {"value": 1.0}}})
    store = _store_of(context)
    recorded = threading.Event()
    waiting = threading.Event()
    real = store._record_history

    def record_later(*args: Any) -> None:
        assert recorded.wait(10)
        real(*args)

    monkeypatch.setattr(store, "_record_history", record_later)
    writer = threading.Thread(target=_write, args=(store, "0", "t1", 9.0))

    def let_it_settle(_seconds: float) -> None:
        waiting.set()
        recorded.set()
        writer.join(10)

    monkeypatch.setattr(params_sync.time, "sleep", let_it_settle)
    writer.start()
    while (state := store.read_state(_target("0"))) is None or not state.unsettled:
        pass

    assert _sync(context, MagicMock()).params_file_names == ["t1.yaml"]
    assert waiting.is_set()
    assert updater.held == {("0", "t1"): 9.0}


def _pushing_context(monkeypatch, push) -> PublicationContext:
    record = MockExecutionRecord()
    monkeypatch.setattr(record, "note", SimpleNamespace(), raising=False)
    monkeypatch.setattr(record, "save", MagicMock(), raising=False)
    context = replace(
        _context(record, execution_id="exec-1", push_config=GitHubPushConfig(enabled=True)),
        github_integration=MagicMock(push_files=push),
    )
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: None)
    monkeypatch.setattr(GitHubIntegration, "check_credentials", staticmethod(lambda: True))
    _history_with_completed(monkeypatch, [])
    return context


def test_a_push_holds_the_chip_and_the_checkout_and_releases_them(init_db, monkeypatch):
    leases = MongoBackendApplyLeaseStore()
    other = LeaseHolder("other", "another writer")
    during: list[object] = []
    claims = (ResourceClaim("chip:chip_1"), ResourceClaim("config-repository", "shared"))

    def push(_config):
        during.extend(leases.try_acquire(claim, other, BACKEND_APPLY_LEASE_TTL) for claim in claims)
        return {"all_params": {"commit": "abc"}}

    context = _pushing_context(monkeypatch, push)

    assert push_to_github_if_configured(context, MagicMock(), None) == {
        "all_params": {"commit": "abc"}
    }
    assert during == [None, None]
    for claim in claims:
        assert leases.try_acquire(claim, other, BACKEND_APPLY_LEASE_TTL) is not None


def test_a_push_is_skipped_while_another_transaction_changes_the_files(init_db, monkeypatch):
    monkeypatch.setattr(publication, "_RESOURCE_WAIT_SECONDS", 0.0)
    push = MagicMock()
    context = _pushing_context(monkeypatch, push)
    MongoBackendApplyLeaseStore().try_acquire(
        ResourceClaim("config-repository", "shared"),
        LeaseHolder("a", "the manual edit m-1"),
        BACKEND_APPLY_LEASE_TTL,
    )

    result = push_to_github_if_configured(context, MagicMock(), None)

    assert result is not None
    assert "the manual edit m-1" in str(result["error"])
    push.assert_not_called()


def test_a_push_whose_lease_was_taken_over_during_the_sync_is_refused(init_db, monkeypatch):
    push = MagicMock()
    context = _pushing_context(monkeypatch, push)

    def lose_the_lease(_context, _logger, _resources):
        MongoBackendApplyLeaseStore().release_holder("publication:exec-1")
        return publication.SyncedPush(GitHubPushConfig())

    monkeypatch.setattr(publication, "sync_backend_params_before_push", lose_the_lease)

    result = push_to_github_if_configured(context, MagicMock(), None)

    assert result is not None
    assert "taken over" in str(result["error"])
    push.assert_not_called()


def test_a_withheld_file_is_reported_with_the_push(init_db, monkeypatch):
    push = MagicMock(return_value={"calib_note": "abc"})
    context = _pushing_context(monkeypatch, push)
    monkeypatch.setattr(
        publication,
        "sync_backend_params_before_push",
        lambda *_args: publication.SyncedPush(GitHubPushConfig(), "Withheld t1.yaml"),
    )

    result = push_to_github_if_configured(context, MagicMock(), None)

    assert result == {"calib_note": "abc", "error": "Withheld t1.yaml"}
    assert context.record.note.github_push_results == result


def test_a_lease_lost_during_the_sync_skips_the_push(init_db, monkeypatch):
    push = MagicMock()
    context = _pushing_context(monkeypatch, push)
    record: Any = context.record
    record.calib_data.qubit = {"0": {"t1": {"value": 1.0}}, "1": {"t1": {"value": 2.0}}}
    context = replace(context, calibration_state=_stored(record.calib_data.qubit))
    updater = _Files(
        lambda _qid: MongoBackendApplyLeaseStore().release_holder("publication:exec-1")
    )
    monkeypatch.setattr(context.backend, "create_params_updater", lambda _chip_id=None: updater)

    result = push_to_github_if_configured(context, MagicMock(), None)

    assert result is not None
    assert "taken over" in str(result["error"])
    assert updater.held == {("0", "t1"): 1.0}
    push.assert_not_called()
