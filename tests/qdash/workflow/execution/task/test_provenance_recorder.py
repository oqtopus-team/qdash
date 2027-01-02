"""Tests for ProvenanceRecorder."""

from datetime import UTC, datetime
from typing import Any, ClassVar
from unittest.mock import MagicMock

import pytest

from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
from qdash.dbmodel.provenance.provenance import ProvenanceRelationType
from qdash.plugin_sdk import ParameterModel
from qdash.repository.provenance import parameter_version_entity_id
from qdash.workflow.execution.task.results.provenance_recorder import ProvenanceRecorder


class TestProvenanceRecorder:
    """Test ProvenanceRecorder."""

    @pytest.fixture
    def mock_repos(self):
        """Create mock repositories."""
        param_version_repo = MagicMock()
        provenance_relation_repo = MagicMock()
        activity_repo = MagicMock()
        return {
            "param_version": param_version_repo,
            "provenance_relation": provenance_relation_repo,
            "activity": activity_repo,
        }

    @pytest.fixture
    def recorder(self, mock_repos):
        """Create a recorder with mock repositories."""
        return ProvenanceRecorder(
            parameter_version_repo=mock_repos["param_version"],
            provenance_relation_repo=mock_repos["provenance_relation"],
            activity_repo=mock_repos["activity"],
        )

    @pytest.fixture
    def sample_task(self):
        """Create a sample task with input and output parameters."""
        task = QubitTaskModel(
            name="CheckRabi",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
            input_parameters={
                "qubit_frequency": {"value": 5.0, "unit": "GHz"},
                "pi_amplitude": {"value": 0.5, "unit": "a.u."},
            },
            output_parameters={
                "rabi_frequency": ParameterModel(value=50.0, unit="MHz", error=0.5),
            },
        )
        task.start_at = datetime(2025, 1, 1, 10, 0, 0, tzinfo=UTC)
        task.end_at = datetime(2025, 1, 1, 10, 5, 0, tzinfo=UTC)
        return task

    @pytest.fixture
    def sample_execution_model(self):
        """Create a sample execution model."""
        return ExecutionModel(
            username="test-user",
            name="test-execution",
            execution_id="exec-001",
            chip_id="chip-001",
            project_id="project-001",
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

    def test_record_from_task_creates_activity(
        self, recorder, mock_repos, sample_task, sample_execution_model
    ):
        """Test record_from_task creates an activity record."""
        mock_repos["param_version"].get_current.return_value = None

        mock_entity = MagicMock()
        mock_entity.entity_id = "test-entity-id"
        mock_repos["param_version"].create_version.return_value = mock_entity

        recorder.record_from_task(sample_task, sample_execution_model)

        mock_repos["activity"].create_activity.assert_called_once_with(
            execution_id="exec-001",
            task_id=sample_task.task_id,
            task_name="CheckRabi",
            project_id="project-001",
            task_type=sample_task.task_type,
            qid="Q0",
            chip_id="chip-001",
            started_at=sample_task.start_at,
            ended_at=sample_task.end_at,
            status=sample_task.status,
        )

    def test_record_from_task_records_used_relations_for_inputs(
        self, recorder, mock_repos, sample_task, sample_execution_model
    ):
        """Test record_from_task records 'used' relations for input parameters."""
        mock_current_param = MagicMock()
        mock_current_param.entity_id = "existing-param-entity"
        mock_repos["param_version"].get_current.return_value = mock_current_param

        mock_entity = MagicMock()
        mock_entity.entity_id = "new-entity-id"
        mock_repos["param_version"].create_version.return_value = mock_entity

        recorder.record_from_task(sample_task, sample_execution_model)

        # Should have called get_current for each input parameter
        assert mock_repos["param_version"].get_current.call_count == 2

        # Verify "used" relations were created for inputs
        used_calls = [
            c
            for c in mock_repos["provenance_relation"].create_relation.call_args_list
            if c.kwargs.get("relation_type") == ProvenanceRelationType.USED
        ]
        assert len(used_calls) == 2

    @staticmethod
    def _used_targets(mock_repos):
        return [
            c.kwargs["target_id"]
            for c in mock_repos["provenance_relation"].create_relation.call_args_list
            if c.kwargs.get("relation_type") == ProvenanceRelationType.USED
        ]

    def test_input_with_recorded_producer_uses_that_exact_version(
        self, recorder, mock_repos, sample_execution_model
    ):
        """A newer current version never replaces the producer the input recorded."""
        task = QubitTaskModel(
            name="CheckRabi",
            qid="Q0",
            input_parameters={
                "qubit_frequency": {"value": 5.0, "execution_id": "old-exec", "task_id": "old-t"},
            },
        )
        mock_repos["param_version"].get_by_entity_id.return_value = MagicMock(
            project_id="project-001"
        )
        mock_repos["param_version"].get_current.return_value = MagicMock(
            entity_id="qubit_frequency:Q0:new-exec:new-t"
        )

        recorder.record_from_task(task, sample_execution_model)

        mock_repos["param_version"].get_by_entity_id.assert_called_once_with(
            "qubit_frequency:Q0:old-exec:old-t"
        )
        assert self._used_targets(mock_repos) == ["qubit_frequency:Q0:old-exec:old-t"]

    @pytest.mark.parametrize(
        ("current_producer", "expected"),
        [(("old-exec", "old-t"), ["current-entity"]), (("new-exec", "new-t"), [])],
    )
    def test_input_with_unknown_recorded_version_links_only_a_matching_current(
        self, recorder, mock_repos, sample_execution_model, current_producer, expected
    ):
        task = QubitTaskModel(
            name="CheckRabi",
            qid="Q0",
            input_parameters={
                "qubit_frequency": ParameterModel(
                    value=5.0, execution_id="old-exec", task_id="old-t"
                ),
            },
        )
        mock_repos["param_version"].get_by_entity_id.return_value = None
        mock_repos["param_version"].get_current.return_value = MagicMock(
            entity_id="current-entity",
            execution_id=current_producer[0],
            task_id=current_producer[1],
        )

        recorder.record_from_task(task, sample_execution_model)

        assert self._used_targets(mock_repos) == expected

    def test_record_from_task_creates_output_parameter_versions(
        self, recorder, mock_repos, sample_task, sample_execution_model
    ):
        """Test record_from_task creates parameter versions for outputs."""
        mock_repos["param_version"].get_current.return_value = None

        mock_entity = MagicMock()
        mock_entity.entity_id = "output-entity-id"
        mock_repos["param_version"].create_version.return_value = mock_entity

        recorder.record_from_task(sample_task, sample_execution_model)

        mock_repos["param_version"].create_version.assert_called_once_with(
            parameter_name="rabi_frequency",
            qid="Q0",
            value=50.0,
            execution_id="exec-001",
            task_id=sample_task.task_id,
            project_id="project-001",
            task_name="CheckRabi",
            chip_id="chip-001",
            unit="MHz",
            error=0.5,
            value_type="float",
        )

    def test_record_from_task_records_generated_by_relation(
        self, recorder, mock_repos, sample_task, sample_execution_model
    ):
        """Test record_from_task records 'wasGeneratedBy' relation for outputs."""
        mock_repos["param_version"].get_current.return_value = None

        mock_entity = MagicMock()
        mock_entity.entity_id = "output-entity-id"
        mock_repos["param_version"].create_version.return_value = mock_entity

        recorder.record_from_task(sample_task, sample_execution_model)

        generated_by_calls = [
            c
            for c in mock_repos["provenance_relation"].create_relation.call_args_list
            if c.kwargs.get("relation_type") == ProvenanceRelationType.GENERATED_BY
        ]
        assert len(generated_by_calls) == 1
        assert generated_by_calls[0].kwargs["source_id"] == "output-entity-id"
        assert generated_by_calls[0].kwargs["target_id"] == f"exec-001:{sample_task.task_id}"

    @pytest.mark.parametrize("status", [TaskStatusModel.FAILED, TaskStatusModel.RUNNING])
    def test_unfinished_task_creates_no_output_versions(
        self, recorder, mock_repos, sample_task, sample_execution_model, status
    ):
        """Only a completed task generated its outputs; others keep activity and USED edges."""
        sample_task.status = status
        mock_repos["param_version"].get_current.return_value = MagicMock(entity_id="input-entity")

        recorder.record_from_task(sample_task, sample_execution_model)

        mock_repos["param_version"].create_version.assert_not_called()
        relation_types = {
            c.kwargs["relation_type"]
            for c in mock_repos["provenance_relation"].create_relation.call_args_list
        }
        assert relation_types == {ProvenanceRelationType.USED}
        mock_repos["activity"].create_activity.assert_called_once()

    def test_record_from_task_records_derived_from_relations(
        self, recorder, mock_repos, sample_task, sample_execution_model
    ):
        """Test record_from_task records 'wasDerivedFrom' relations."""
        mock_input_param = MagicMock()
        mock_input_param.entity_id = "input-entity-id"
        mock_repos["param_version"].get_current.return_value = mock_input_param

        mock_output_entity = MagicMock()
        mock_output_entity.entity_id = "output-entity-id"
        mock_repos["param_version"].create_version.return_value = mock_output_entity

        recorder.record_from_task(sample_task, sample_execution_model)

        derived_from_calls = [
            c
            for c in mock_repos["provenance_relation"].create_relation.call_args_list
            if c.kwargs.get("relation_type") == ProvenanceRelationType.DERIVED_FROM
        ]
        # Should have 2 derived_from relations (one for each input parameter)
        assert len(derived_from_calls) == 2
        for call_obj in derived_from_calls:
            assert call_obj.kwargs["source_id"] == "output-entity-id"
            assert call_obj.kwargs["target_id"] == "input-entity-id"

    def test_record_from_task_handles_dict_output_parameters(
        self, recorder, mock_repos, sample_execution_model
    ):
        """Test record_from_task handles dict-style output parameters."""
        task = QubitTaskModel(
            name="CheckT1",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
            input_parameters={},
            output_parameters={
                "t1": {"value": 100.0, "unit": "us", "error": 5.0, "value_type": "float"},
            },
        )

        mock_repos["param_version"].get_current.return_value = None

        mock_entity = MagicMock()
        mock_entity.entity_id = "t1-entity-id"
        mock_repos["param_version"].create_version.return_value = mock_entity

        recorder.record_from_task(task, sample_execution_model)

        mock_repos["param_version"].create_version.assert_called_once_with(
            parameter_name="t1",
            qid="Q0",
            value=100.0,
            execution_id="exec-001",
            task_id=task.task_id,
            project_id="project-001",
            task_name="CheckT1",
            chip_id="chip-001",
            unit="us",
            error=5.0,
            value_type="float",
        )

    def test_record_from_task_handles_raw_value_output_parameters(
        self, recorder, mock_repos, sample_execution_model
    ):
        """Test record_from_task handles raw value output parameters."""
        task = QubitTaskModel(
            name="CheckT2",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
            input_parameters={},
            output_parameters={"t2": 50.0},
        )

        mock_repos["param_version"].get_current.return_value = None

        mock_entity = MagicMock()
        mock_entity.entity_id = "t2-entity-id"
        mock_repos["param_version"].create_version.return_value = mock_entity

        recorder.record_from_task(task, sample_execution_model)

        mock_repos["param_version"].create_version.assert_called_once_with(
            parameter_name="t2",
            qid="Q0",
            value=50.0,
            execution_id="exec-001",
            task_id=task.task_id,
            project_id="project-001",
            task_name="CheckT2",
            chip_id="chip-001",
            unit="",
            error=0.0,
            value_type="float",
        )

    def test_record_from_task_records_each_published_frequency_target(
        self, recorder, mock_repos, sample_execution_model
    ):
        task = QubitTaskModel(
            name="CheckChevron",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
            input_parameters={},
            output_parameters={
                "qubit_frequency": {
                    "value": 5.2,
                    "unit": "GHz",
                    "database_updated": True,
                    "database_updates": [
                        {
                            "parameter_name": "qubit_frequency",
                            "updated_value": 5.2,
                            "updated": True,
                        },
                        {
                            "parameter_name": "control_frequency",
                            "updated_value": 5.2,
                            "updated": True,
                        },
                    ],
                }
            },
        )
        qubit_frequency_entity = MagicMock(entity_id="qubit-frequency-entity")
        control_frequency_entity = MagicMock(entity_id="control-frequency-entity")
        mock_repos["param_version"].create_version.side_effect = [
            qubit_frequency_entity,
            control_frequency_entity,
        ]

        recorder.record_from_task(task, sample_execution_model)

        version_calls = mock_repos["param_version"].create_version.call_args_list
        assert [call.kwargs["parameter_name"] for call in version_calls] == [
            "qubit_frequency",
            "control_frequency",
        ]
        derived_calls = [
            call
            for call in mock_repos["provenance_relation"].create_relation.call_args_list
            if call.kwargs.get("relation_type") == ProvenanceRelationType.DERIVED_FROM
        ]
        assert derived_calls == []

    def test_record_from_task_skips_unsuccessful_database_updates(
        self, recorder, mock_repos, sample_execution_model
    ):
        task = QubitTaskModel(
            name="CheckChevron",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
            input_parameters={},
            output_parameters={
                "qubit_frequency": {
                    "value": 5.2,
                    "unit": "GHz",
                    "database_updated": False,
                    "database_updates": [
                        {
                            "parameter_name": "qubit_frequency",
                            "updated_value": 5.2,
                            "updated": False,
                        }
                    ],
                }
            },
        )

        recorder.record_from_task(task, sample_execution_model)

        mock_repos["param_version"].create_version.assert_not_called()

    def test_record_from_task_does_not_raise_on_error(
        self, recorder, mock_repos, sample_task, sample_execution_model
    ):
        """Test record_from_task logs error but does not raise."""
        mock_repos["activity"].create_activity.side_effect = Exception("DB Error")

        # Should not raise
        recorder.record_from_task(sample_task, sample_execution_model)

    def test_record_from_task_with_no_output_parameters(
        self, recorder, mock_repos, sample_execution_model
    ):
        """Test record_from_task with no output parameters."""
        task = QubitTaskModel(
            name="CheckQubit",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
            input_parameters={"qubit_frequency": {"value": 5.0}},
            output_parameters={},
        )

        mock_input_param = MagicMock()
        mock_input_param.entity_id = "input-entity-id"
        mock_repos["param_version"].get_current.return_value = mock_input_param

        recorder.record_from_task(task, sample_execution_model)

        # Activity should still be created
        mock_repos["activity"].create_activity.assert_called_once()
        # No output versions should be created
        mock_repos["param_version"].create_version.assert_not_called()
        # Only "used" relations should be created
        assert mock_repos["provenance_relation"].create_relation.call_count == 1

    def test_record_from_task_with_no_input_parameters(
        self, recorder, mock_repos, sample_execution_model
    ):
        """Test record_from_task with no input parameters."""
        task = QubitTaskModel(
            name="InitQubit",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
            input_parameters={},
            output_parameters={
                "initial_value": ParameterModel(value=0.0, unit="", error=0.0),
            },
        )

        mock_entity = MagicMock()
        mock_entity.entity_id = "init-entity-id"
        mock_repos["param_version"].create_version.return_value = mock_entity

        recorder.record_from_task(task, sample_execution_model)

        # Activity should be created
        mock_repos["activity"].create_activity.assert_called_once()
        # Output version should be created
        mock_repos["param_version"].create_version.assert_called_once()
        # Only "wasGeneratedBy" relation should be created (no "used" or "wasDerivedFrom")
        assert mock_repos["provenance_relation"].create_relation.call_count == 1
        call_obj = mock_repos["provenance_relation"].create_relation.call_args
        assert call_obj.kwargs["relation_type"] == ProvenanceRelationType.GENERATED_BY

    def test_default_repos_are_created(self):
        """Test that default repositories are created if not provided."""
        recorder = ProvenanceRecorder()

        assert recorder.parameter_version_repo is not None
        assert recorder.provenance_relation_repo is not None
        assert recorder.activity_repo is not None


class TestTaskHistoryRecorderWithProvenance:
    """Test TaskHistoryRecorder integration with ProvenanceRecorder."""

    @pytest.fixture
    def mock_task_repos(self):
        """Create mock repositories for TaskHistoryRecorder."""
        return {
            "task_result_history": MagicMock(),
            "chip_history": MagicMock(),
        }

    @pytest.fixture
    def mock_provenance_recorder(self):
        """Create a mock ProvenanceRecorder."""
        return MagicMock()

    @pytest.fixture
    def sample_task(self):
        """Create a sample task."""
        return QubitTaskModel(
            name="CheckRabi",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
        )

    @pytest.fixture
    def sample_execution_model(self):
        """Create a sample execution model."""
        return ExecutionModel(
            username="test-user",
            name="test-execution",
            execution_id="exec-001",
            chip_id="chip-001",
            project_id="project-001",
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

    def test_record_task_result_calls_provenance_when_enabled(
        self,
        mock_task_repos,
        mock_provenance_recorder,
        sample_task,
        sample_execution_model,
    ):
        """Test record_task_result calls provenance recorder when provided."""
        from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

        recorder = TaskHistoryRecorder(
            task_result_history_repo=mock_task_repos["task_result_history"],
            chip_history_repo=mock_task_repos["chip_history"],
            provenance_recorder=mock_provenance_recorder,
        )

        recorder.record_task_result(sample_task, sample_execution_model)

        mock_provenance_recorder.record_from_task.assert_called_once_with(
            sample_task, sample_execution_model
        )

    def test_record_task_result_does_not_call_provenance_when_disabled(
        self,
        mock_task_repos,
        sample_task,
        sample_execution_model,
    ):
        """Test record_task_result does not call provenance when not provided."""
        from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

        recorder = TaskHistoryRecorder(
            task_result_history_repo=mock_task_repos["task_result_history"],
            chip_history_repo=mock_task_repos["chip_history"],
            provenance_recorder=None,
        )

        recorder.record_task_result(sample_task, sample_execution_model)

        # Should not raise and task should still be saved
        mock_task_repos["task_result_history"].save.assert_called_once()

    def test_record_task_result_continues_on_provenance_error(
        self,
        mock_task_repos,
        mock_provenance_recorder,
        sample_task,
        sample_execution_model,
    ):
        """Test record_task_result continues even if provenance fails."""
        from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

        mock_provenance_recorder.record_from_task.side_effect = Exception("Provenance Error")

        recorder = TaskHistoryRecorder(
            task_result_history_repo=mock_task_repos["task_result_history"],
            chip_history_repo=mock_task_repos["chip_history"],
            provenance_recorder=mock_provenance_recorder,
        )

        # Should not raise
        recorder.record_task_result(sample_task, sample_execution_model)

        # Task should still be saved
        mock_task_repos["task_result_history"].save.assert_called_once()


class TestInputResolutionAcrossChips:
    """An input without a recorded producer links the current version on the task's chip."""

    @staticmethod
    def _execution(chip_id: str) -> ExecutionModel:
        return ExecutionModel(
            username="test-user",
            name="test-execution",
            execution_id=f"exec-{chip_id}",
            chip_id=chip_id,
            project_id="project-001",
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

    def test_used_and_derived_edges_point_at_the_same_chip(self, init_db):
        from qdash.dbmodel.provenance.provenance import ProvenanceRelationDocument
        from qdash.repository.provenance import MongoParameterVersionRepository

        versions = MongoParameterVersionRepository()
        on_chip = {
            chip_id: versions.create_version(
                parameter_name="qubit_frequency",
                qid="Q0",
                value=5.0,
                execution_id=f"seed-{chip_id}",
                task_id="seed",
                project_id="project-001",
                chip_id=chip_id,
            ).entity_id
            for chip_id in ("chip-A", "chip-B")
        }
        task = QubitTaskModel(
            name="CheckRabi",
            qid="Q0",
            status=TaskStatusModel.COMPLETED,
            input_parameters={"qubit_frequency": {"value": 5.0, "unit": "GHz"}},
            output_parameters={"rabi_frequency": ParameterModel(value=50.0, unit="MHz")},
        )

        ProvenanceRecorder().record_from_task(task, self._execution("chip-A"))

        def targets(relation_type: ProvenanceRelationType) -> list[str]:
            return [
                relation.target_id
                for relation in ProvenanceRelationDocument.find(
                    {"relation_type": relation_type.value}
                ).run()
            ]

        assert targets(ProvenanceRelationType.USED) == [on_chip["chip-A"]]
        assert targets(ProvenanceRelationType.DERIVED_FROM) == [on_chip["chip-A"]]


class TestTerminalOnlyProvenance:
    """TaskHistoryRecorder writes provenance only once the task reaches a terminal status."""

    @staticmethod
    def _execution() -> ExecutionModel:
        return TestInputResolutionAcrossChips._execution("chip-001")

    @pytest.mark.parametrize(
        ("status", "recorded"),
        [
            (TaskStatusModel.SCHEDULED, False),
            (TaskStatusModel.PENDING, False),
            (TaskStatusModel.RUNNING, False),
            (TaskStatusModel.COMPLETED, True),
            (TaskStatusModel.FAILED, True),
            (TaskStatusModel.SKIPPED, True),
            (TaskStatusModel.CANCELLED, True),
        ],
    )
    def test_provenance_follows_terminal_status(
        self, status: TaskStatusModel, recorded: bool
    ) -> None:
        from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

        task_result_history = MagicMock()
        provenance = MagicMock()
        recorder = TaskHistoryRecorder(
            task_result_history_repo=task_result_history,
            chip_history_repo=MagicMock(),
            provenance_recorder=provenance,
        )
        task = QubitTaskModel(name="CheckRabi", qid="Q0", status=status)

        recorder.record_task_result(task, self._execution())

        task_result_history.save.assert_called_once()
        assert provenance.record_from_task.called is recorded

    @staticmethod
    def _lifecycle(final_status: TaskStatusModel) -> list[QubitTaskModel]:
        """The start, post-resolve_inputs, and final records the task runner writes for one task."""
        start = QubitTaskModel(
            name="CheckRabi",
            qid="Q0",
            status=TaskStatusModel.RUNNING,
            input_parameters={"qubit_frequency": {"value": 5.0, "unit": "GHz"}},
        )
        start.start_at = datetime(2025, 1, 1, 10, 0, 0, tzinfo=UTC)
        resolved = start.model_copy(deep=True)
        resolved.input_parameters["pi_amplitude"] = {"value": 0.5, "unit": "a.u."}
        final = resolved.model_copy(deep=True)
        final.status = final_status
        final.end_at = datetime(2025, 1, 1, 10, 5, 0, tzinfo=UTC)
        if final_status == TaskStatusModel.COMPLETED:
            final.output_parameters = {"rabi_frequency": ParameterModel(value=50.0, unit="MHz")}
        return [start, resolved, final]

    @staticmethod
    def _provenance_state(db: Any) -> dict[str, list[dict[str, Any]]]:
        volatile = {"_id", "valid_from", "created_at"}
        return {
            name: sorted(
                (
                    {key: value for key, value in row.items() if key not in volatile}
                    for row in db[name].find()
                ),
                key=repr,
            )
            for name in ("provenance_activities", "parameter_versions", "provenance_relations")
        }

    def _record(self, db: Any, tasks: list[QubitTaskModel], *, every_write: bool) -> Any:
        from qdash.repository.provenance import MongoParameterVersionRepository
        from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

        for name in ("provenance_activities", "parameter_versions", "provenance_relations"):
            db[name].delete_many({})
        seeds = MongoParameterVersionRepository()
        for name, value in (("qubit_frequency", 5.0), ("pi_amplitude", 0.5)):
            seeds.create_version(
                parameter_name=name,
                qid="Q0",
                value=value,
                execution_id="seed",
                task_id=f"seed-{name}",
                project_id="project-001",
                chip_id="chip-001",
            )
        provenance = ProvenanceRecorder()
        recorder = TaskHistoryRecorder(
            task_result_history_repo=MagicMock(),
            chip_history_repo=MagicMock(),
            provenance_recorder=provenance,
        )
        for task in tasks:
            if every_write:
                provenance.record_from_task(task, self._execution())
            else:
                recorder.record_task_result(task, self._execution())
        return self._provenance_state(db)

    @pytest.mark.parametrize("final_status", [TaskStatusModel.COMPLETED, TaskStatusModel.FAILED])
    def test_terminal_only_provenance_matches_recording_every_write(
        self, init_db: Any, final_status: TaskStatusModel
    ) -> None:
        tasks = self._lifecycle(final_status)

        every_write = self._record(init_db, tasks, every_write=True)
        terminal_only = self._record(init_db, tasks, every_write=False)

        assert terminal_only == every_write
        relation_types = {row["relation_type"] for row in terminal_only["provenance_relations"]}
        assert ProvenanceRelationType.USED.value in relation_types
        if final_status == TaskStatusModel.COMPLETED:
            assert relation_types >= {
                ProvenanceRelationType.GENERATED_BY.value,
                ProvenanceRelationType.DERIVED_FROM.value,
            }
        assert [row["status"] for row in terminal_only["provenance_activities"]] == [final_status]


class TestWithdrawParameter:
    """Withdrawing what a task recorded never fails its caller."""

    IDENTITY: ClassVar[dict[str, Any]] = {
        "project_id": "proj",
        "parameter_name": "amplitude",
        "qid": "0",
        "execution_id": "exec-1",
        "task_id": "task-1",
    }

    def test_the_version_is_named_by_the_entity_id_it_was_recorded_under(self) -> None:
        versions = MagicMock()
        ProvenanceRecorder(versions, MagicMock(), MagicMock()).withdraw_parameter(**self.IDENTITY)
        versions.withdraw_version.assert_called_once_with(
            project_id="proj",
            entity_id=parameter_version_entity_id(
                parameter_name="amplitude", qid="0", execution_id="exec-1", task_id="task-1"
            ),
            restore_previous=True,
        )

    def test_a_failure_is_only_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        versions = MagicMock()
        versions.withdraw_version.side_effect = RuntimeError("provenance is down")
        ProvenanceRecorder(versions, MagicMock(), MagicMock()).withdraw_parameter(**self.IDENTITY)
        assert "still shows the withdrawn amplitude" in caplog.text

    def test_a_repository_that_cannot_withdraw_is_left_alone(self) -> None:
        versions = MagicMock(spec=["create_version", "get_current", "get_by_entity_id"])
        ProvenanceRecorder(versions, MagicMock(), MagicMock()).withdraw_parameter(**self.IDENTITY)
        assert versions.mock_calls == []
