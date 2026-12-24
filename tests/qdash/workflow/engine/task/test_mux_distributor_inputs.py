"""Distributed MUX members record their own inputs and provenance USED edges."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, patch

from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.provenance import ProvenanceRelationType
from qdash.plugin_sdk import InputParameterModel, PostProcessResult, RunResult
from qdash.workflow.engine.task.artifacts import TaskArtifactSaver
from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.mux_distributor import MuxDistributor
from qdash.workflow.engine.task.parameter_resolver import TaskParameterResolver
from qdash.workflow.engine.task.postprocess_policy import PostprocessApplier
from qdash.workflow.engine.task.provenance_recorder import ProvenanceRecorder
from qdash.workflow.engine.task.result_processor import TaskResultProcessor
from qdash.workflow.engine.task.state_manager import TaskStateManager
from qdash_qubex.tasks.cw.check_resonator_qubit_mapping import (
    CheckResonatorQubitMapping,
)

if TYPE_CHECKING:
    from qdash.datamodel.task import BaseTaskResultModel

_QIDS = ["44", "45", "46", "47"]
_REPRESENTATIVE = "44"


def _stored(qid: str) -> dict[str, Any]:
    """Calibration written by each qubit's own CheckResonatorSpectroscopy."""
    if qid == "47":
        # A dead qubit without any prior calibration.
        return {}
    return {
        "readout_frequency": {
            "value": 10.0 + int(qid) / 100,
            "unit": "GHz",
            "execution_id": f"spec-exec-{qid}",
            "task_id": f"spec-task-{qid}",
            "calibrated_at": "2026-12-07T00:00:00+09:00",
        },
        "readout_amplitude": {
            "value": 0.01 * int(qid),
            "unit": "a.u.",
            "execution_id": f"spec-exec-{qid}",
            "task_id": f"spec-task-{qid}",
        },
    }


class _MappingProbe(CheckResonatorQubitMapping):
    """The real task's input declarations, with a postprocess that rejects some qids."""

    name: str = ""

    def __init__(self, rejected: set[str]) -> None:
        super().__init__()
        self.rejected = rejected

    @override
    def get_name(self) -> str:
        return CheckResonatorQubitMapping.name

    @override
    def postprocess(self, backend: Any, qid: str, run_result: RunResult) -> PostProcessResult:
        if qid in self.rejected:
            return PostProcessResult(
                output_parameters={}, validation_error=f"no response for qid={qid}"
            )
        return PostProcessResult(output_parameters={})


def _execution_model() -> ExecutionModel:
    return ExecutionModel(
        username="user",
        name="bringup",
        execution_id="exec-1",
        chip_id="chip-1",
        project_id="project-1",
        calib_data_path="/tmp/calib",
        tags=[],
        note={},
        status=ExecutionStatusModel.RUNNING,
        start_at=None,
        end_at=None,
        elapsed_time=None,
        message="",
        system_info=SystemInfoModel(),
    )


class _Versions:
    """Parameter versions by entity ID; the latest added per (parameter, qid) is current."""

    def __init__(self) -> None:
        self.by_id: dict[str, SimpleNamespace] = {}
        self.current: dict[tuple[str, str], SimpleNamespace] = {}

    def add(self, parameter_name: str, qid: str, execution_id: str, task_id: str) -> str:
        entity_id = f"{parameter_name}:{qid}:{execution_id}:{task_id}"
        entity = SimpleNamespace(
            entity_id=entity_id,
            project_id="project-1",
            execution_id=execution_id,
            task_id=task_id,
        )
        self.by_id[entity_id] = entity
        self.current[(parameter_name, qid)] = entity
        return entity_id

    def get_current(self, project_id: str, parameter_name: str, qid: str) -> Any:
        return self.current.get((parameter_name, qid))

    def get_by_entity_id(self, entity_id: str) -> Any:
        return self.by_id.get(entity_id)

    def create_version(self, **version: Any) -> Any:
        entity_id = self.add(
            version["parameter_name"], version["qid"], version["execution_id"], version["task_id"]
        )
        return self.by_id[entity_id]


class _Harness:
    def __init__(self, task: _MappingProbe) -> None:
        self.task = task
        self.state_manager = TaskStateManager(qids=_QIDS)
        self.saved: dict[str, BaseTaskResultModel] = {}
        history_repo = MagicMock()
        history_repo.save.side_effect = lambda model, _execution: self.saved.__setitem__(
            model.qid, deepcopy(model)
        )
        self.versions = _Versions()
        self.relations = MagicMock()
        provenance = ProvenanceRecorder(
            parameter_version_repo=cast("Any", self.versions),
            provenance_relation_repo=self.relations,
            activity_repo=MagicMock(),
        )
        self.distributor = MuxDistributor(
            state_manager=self.state_manager,
            execution_id="exec-1",
            history_recorder=TaskHistoryRecorder(
                task_result_history_repo=history_repo,
                chip_history_repo=MagicMock(),
                provenance_recorder=provenance,
            ),
            mux_mapping=MuxMapping.from_groups({11: _QIDS}),
        )
        self.applier = PostprocessApplier(
            state_manager=self.state_manager,
            result_processor=TaskResultProcessor(),
            execution_id="exec-1",
            artifacts=TaskArtifactSaver(self.state_manager, MagicMock()),
            save_result=MagicMock(),
            record_rejected_note=MagicMock(),
            mux_distributor=self.distributor,
        )

    def distribute(self, *, register_stored_versions: bool = True) -> None:
        # The executor has already run and recorded the representative.
        name, task_type = self.task.get_name(), self.task.get_task_type()
        self.state_manager.ensure_task_exists(name, task_type, _REPRESENTATIVE)
        self.state_manager.put_input_parameters(
            name, self.task.input_parameters, task_type, _REPRESENTATIVE
        )
        # Each stored value is the current version its producer recorded.
        for qid in _QIDS if register_stored_versions else []:
            for parameter_name, stored in _stored(qid).items():
                self.versions.add(
                    parameter_name, qid, stored.get("execution_id", ""), stored.get("task_id", "")
                )
        backend = SimpleNamespace(
            config={"project_id": "project-1", "chip_id": "chip-1"},
            get_qubit_calibration_data=_stored_calibration,
        )
        record = SimpleNamespace(to_datamodel=_execution_model)
        self.distributor.distribute(
            cast("Any", self.task),
            cast("Any", backend),
            cast("Any", record),
            RunResult(raw_result={}),
            _REPRESENTATIVE,
            apply=self.applier.apply,
        )

    def used_entities(self) -> list[str]:
        return [
            call.kwargs["target_id"]
            for call in self.relations.create_relation.call_args_list
            if call.kwargs["relation_type"] == ProvenanceRelationType.USED
        ]


def _stored_calibration(qid: str) -> dict[str, Any]:
    # Looks up ``_stored`` at call time, so tests can patch it.
    return _stored(qid)


def _representative_inputs(task: _MappingProbe) -> dict[str, InputParameterModel]:
    task.input_parameters["readout_frequency"] = InputParameterModel(
        value=10.44, unit="GHz", execution_id="spec-exec-44", task_id="spec-task-44"
    )
    return deepcopy(task.input_parameters)


def test_each_member_records_its_own_stored_inputs() -> None:
    harness = _Harness(_MappingProbe(rejected=set()))
    before = _representative_inputs(harness.task)

    harness.distribute()

    q46 = harness.saved["46"].input_parameters
    assert set(q46) == {"readout_frequency", "readout_amplitude"}
    assert q46["readout_frequency"].value == 10.46
    assert q46["readout_frequency"].execution_id == "spec-exec-46"
    assert q46["readout_frequency"].task_id == "spec-task-46"
    assert q46["readout_frequency"].calibrated_at is not None
    assert q46["readout_amplitude"].value == 0.46
    assert harness.saved["45"].input_parameters["readout_frequency"].task_id == "spec-task-45"
    # The representative's own inputs and record are not touched by the fan-out.
    assert harness.task.input_parameters == before
    representative = harness.state_manager.get_task(
        harness.task.get_name(), harness.task.get_task_type(), _REPRESENTATIVE
    )
    assert representative.input_parameters == before
    assert "44" not in harness.saved


def test_rejected_member_still_records_inputs_and_used_edges() -> None:
    harness = _Harness(_MappingProbe(rejected={"46"}))

    harness.distribute()

    q46 = harness.saved["46"]
    assert q46.status == "failed"
    assert q46.input_parameters["readout_frequency"].task_id == "spec-task-46"
    used = harness.used_entities()
    assert {
        "readout_frequency:46:spec-exec-46:spec-task-46",
        "readout_amplitude:46:spec-exec-46:spec-task-46",
    } <= set(used)
    assert not any(":44:" in entity for entity in used)


def test_member_without_stored_calibration_is_distributed_without_inputs() -> None:
    harness = _Harness(_MappingProbe(rejected=set()))

    harness.distribute()

    q47 = harness.saved["47"]
    assert q47.status == "completed"
    assert q47.input_parameters == {}
    assert not any(":47:" in entity for entity in harness.used_entities())


def test_missing_optional_input_is_left_out() -> None:
    harness = _Harness(_MappingProbe(rejected=set()))
    stored = _stored("45")
    del stored["readout_amplitude"]

    with patch(f"{__name__}._stored", side_effect=lambda qid: stored if qid == "45" else {}):
        harness.distribute()

    assert set(harness.saved["45"].input_parameters) == {"readout_frequency"}


def test_input_lookup_failure_does_not_fail_the_member() -> None:
    harness = _Harness(_MappingProbe(rejected=set()))

    with patch.object(_MappingProbe, "resolve_distributed_inputs", side_effect=RuntimeError):
        harness.distribute()

    assert {qid: model.status for qid, model in harness.saved.items()} == {
        "45": "completed",
        "46": "completed",
        "47": "completed",
    }
    assert harness.saved["46"].input_parameters == {}


def test_a_member_input_changed_after_validation_is_not_recorded() -> None:
    harness = _Harness(_MappingProbe(rejected=set()))
    changed = InputParameterModel(value=10.46, unit="GHz")
    changed.value = float("nan")

    with patch.object(
        _MappingProbe, "resolve_distributed_inputs", return_value={"readout_frequency": changed}
    ):
        harness.distribute()

    assert harness.saved["46"].status == "completed"
    assert harness.saved["46"].input_parameters == {}


def test_reexecution_records_the_member_snapshot_not_current_calibration() -> None:
    harness = _Harness(_MappingProbe(rejected=set()))
    loader = MagicMock()
    loader.requires_snapshot.return_value = True
    loader.get_snapshot.side_effect = lambda _name, qid, _invocation: (
        (
            {
                "readout_frequency": {
                    "value": 9.0,
                    "unit": "GHz",
                    "execution_id": "old-exec",
                    "task_id": "old-46",
                }
            },
            {},
        )
        if qid == "46"
        else None
    )
    harness.distributor._parameter_resolver = TaskParameterResolver(harness.state_manager, loader)

    harness.distribute()

    q46 = harness.saved["46"].input_parameters
    # The optional input absent from the snapshot is recorded as absent.
    assert set(q46) == {"readout_frequency"}
    assert q46["readout_frequency"].value == 9.0
    assert q46["readout_frequency"].task_id == "old-46"
    assert harness.saved["45"].input_parameters == {}


def test_member_resolves_readout_frequency_through_its_fallback_name() -> None:
    harness = _Harness(_MappingProbe(rejected=set()))
    stored = {"resonator_frequency": {"value": 10.46, "unit": "GHz", "task_id": "spec-task-46"}}

    with patch(f"{__name__}._stored", side_effect=lambda qid: stored if qid == "46" else {}):
        harness.distribute()

    frequency = harness.saved["46"].input_parameters["readout_frequency"]
    assert frequency.parameter_name == "resonator_frequency"
    assert frequency.task_id == "spec-task-46"


def test_snapshot_input_uses_its_recorded_version_not_a_newer_current_one() -> None:
    """Q46 was recalibrated after the source run; USED still names the snapshot's producer."""
    harness = _Harness(_MappingProbe(rejected=set()))
    old = harness.versions.add("readout_frequency", "46", "old-exec", "old-46")
    new = harness.versions.add("readout_frequency", "46", "new-exec", "new-46")
    loader = MagicMock()
    loader.requires_snapshot.return_value = True
    loader.get_snapshot.side_effect = lambda _name, qid, _invocation: (
        (
            {
                "readout_frequency": {
                    "value": 9.0,
                    "unit": "GHz",
                    "execution_id": "old-exec",
                    "task_id": "old-46",
                }
            },
            {},
        )
        if qid == "46"
        else None
    )
    harness.distributor._parameter_resolver = TaskParameterResolver(harness.state_manager, loader)

    with patch(f"{__name__}._stored", return_value={}):
        harness.distribute()

    used = harness.used_entities()
    assert old == "readout_frequency:46:old-exec:old-46"
    assert old in used
    assert new not in used


def test_recorded_producer_without_a_version_gets_no_newer_current_edge() -> None:
    harness = _Harness(_MappingProbe(rejected=set()))
    new = harness.versions.add("readout_frequency", "46", "new-exec", "new-46")
    stored = {
        "readout_frequency": {
            "value": 10.46,
            "unit": "GHz",
            "execution_id": "gone-exec",
            "task_id": "gone-46",
        }
    }

    with patch(f"{__name__}._stored", side_effect=lambda qid: stored if qid == "46" else {}):
        harness.distribute(register_stored_versions=False)

    assert harness.saved["46"].input_parameters["readout_frequency"].task_id == "gone-46"
    assert new not in harness.used_entities()
