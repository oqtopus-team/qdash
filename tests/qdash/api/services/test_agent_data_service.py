"""Tests for the task context a chat about a task result opens with."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from qdash.agent.config import AgentConfig, ModelConfig, TaskChatConfig
from qdash.agent.runtime import AgentRuntime


class TestBuildTaskContext:
    """Tests for task context assembly."""

    def _config(self, *, multimodal: bool) -> AgentConfig:
        return AgentConfig(
            enabled=True,
            model=ModelConfig(provider="openai", name="gpt-4.1"),
            task_chat=TaskChatConfig(multimodal=multimodal, max_expected_images=2),
        )

    def test_builds_context_with_history_and_coupling_params(self):
        service = AgentRuntime(data_access=MagicMock())
        knowledge = MagicMock()
        knowledge.to_prompt.return_value = "Prompt body"

        with (
            patch.object(service, "load_qubit_params", return_value={"f01": 5.0}),
            patch.object(
                service,
                "load_task_result",
                return_value={
                    "input_parameters": {"drive_amp": 0.1},
                    "output_parameters": {"t1": {"value": 12.0}},
                    "run_parameters": {"shots": 1024},
                    "figure_path": ["/tmp/figure.png"],
                },
            ),
            patch.object(service, "load_task_history", return_value=[{"task_id": "older"}]),
            patch.object(service, "load_neighbor_qubit_params", return_value={"1": {"t1": 9.0}}),
            patch.object(service, "load_coupling_params", return_value={"0-1": {"g": 0.02}}),
            patch("qdash.datamodel.task_knowledge.get_task_knowledge", return_value=knowledge),
        ):
            result = service.build_task_context(
                project_id="proj-1",
                task_name="CheckZX90",
                chip_id="chip-1",
                qid="0-1",
                task_id="task-1",
                image_base64=None,
                config=self._config(multimodal=False),
            )

        knowledge.to_prompt.assert_called_once_with(include_examples=True)
        assert result.context.task_knowledge_prompt == "Prompt body"
        assert result.context.qubit_params == {"f01": 5.0}
        assert result.context.input_parameters == {"drive_amp": 0.1}
        assert result.context.output_parameters == {"t1": {"value": 12.0}}
        assert result.context.run_parameters == {"shots": 1024}
        # Every chat gets the task's recent runs; a coupling target also gets its parameters.
        assert result.context.history_results == [{"task_id": "older"}]
        assert result.context.neighbor_qubit_params == {}
        assert result.context.coupling_params == {"0-1": {"g": 0.02}}
        assert result.figure_paths == ["/tmp/figure.png"]
        assert result.image_base64 is None
        assert result.expected_images == []

    def test_multimodal_context_loads_missing_figure_and_expected_images(self):
        service = AgentRuntime(data_access=MagicMock())
        knowledge = MagicMock()
        knowledge.to_prompt.return_value = "Prompt body"

        with (
            patch.object(service, "load_qubit_params", return_value={}),
            patch.object(
                service,
                "load_task_result",
                return_value={
                    "input_parameters": {},
                    "output_parameters": {},
                    "run_parameters": {},
                    "figure_path": ["/tmp/figure.png"],
                },
            ),
            patch.object(
                service, "load_figure_as_base64", return_value="encoded-image"
            ) as load_fig,
            patch.object(
                service,
                "collect_expected_images",
                return_value=[("img-1", "expected alt")],
            ) as collect_expected,
            patch("qdash.datamodel.task_knowledge.get_task_knowledge", return_value=knowledge),
        ):
            result = service.build_task_context(
                project_id="proj-1",
                task_name="CheckT1",
                chip_id="chip-1",
                qid="0",
                task_id="task-1",
                image_base64=None,
                config=self._config(multimodal=True),
            )

        load_fig.assert_called_once_with(["/tmp/figure.png"])
        collect_expected.assert_called_once_with(
            knowledge, max_images=2, include_example_images=True
        )
        assert result.image_base64 == "encoded-image"
        assert result.expected_images == [("img-1", "expected alt")]


class TestLoaderWiring:
    """The runtime calls its loaders with the keyword names they declare."""

    def test_history_and_topology_loaders_accept_the_runtime_calls(self):
        service = AgentRuntime(data_access=MagicMock())
        with (
            patch.object(service._history_loader, "load_task_history", return_value=[]) as hist,
            patch.object(
                service._topology_context_loader, "load_neighbor_qubit_params", return_value={}
            ) as neighbors,
            patch.object(
                service._topology_context_loader, "load_coupling_params", return_value={}
            ) as couplings,
        ):
            service.load_task_history("proj-1", "CheckT1", "chip-1", "0", 3)
            service.load_neighbor_qubit_params("proj-1", "chip-1", "0", ["t1"])
            service.load_coupling_params("proj-1", "chip-1", "0", None)
        hist.assert_called_once_with(
            project_id="proj-1", task_name="CheckT1", chip_id="chip-1", qid="0", last_n=3
        )
        neighbors.assert_called_once_with(
            project_id="proj-1", chip_id="chip-1", qid="0", param_names=["t1"]
        )
        couplings.assert_called_once_with(
            project_id="proj-1", chip_id="chip-1", qid="0", param_names=[]
        )

    def test_the_real_loaders_declare_those_keywords(self):
        import inspect

        from qdash.agent.services.history_service import AgentHistoryLoader
        from qdash.agent.services.topology_context_service import TopologyContextLoader

        assert {"project_id", "task_name", "chip_id", "qid", "last_n"} <= set(
            inspect.signature(AgentHistoryLoader.load_task_history).parameters
        )
        for name in ("load_neighbor_qubit_params", "load_coupling_params"):
            assert {"project_id", "chip_id", "qid", "param_names"} <= set(
                inspect.signature(getattr(TopologyContextLoader, name)).parameters
            )


class TestProjectIsolation:
    """A task chat reads only the project it was authorized for."""

    @staticmethod
    def _seed(project_id: str, marker: float) -> None:
        from datetime import UTC, datetime

        from qdash.datamodel.system_info import SystemInfoModel
        from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
        from qdash.dbmodel.hardware.coupling import CouplingDocument
        from qdash.dbmodel.hardware.qubit import QubitDocument

        common = {"project_id": project_id, "username": "tester", "chip_id": "chip-1"}
        QubitDocument(
            **common, qid="0", data={"f01": marker}, system_info=SystemInfoModel()
        ).insert()
        CouplingDocument(
            **common, qid="0-1", data={"zx_rate": marker}, system_info=SystemInfoModel()
        ).insert()
        for qid in ("0", "0-1"):
            TaskResultHistoryDocument(
                **common,
                task_id=f"task-{qid}",
                name="CheckZX90",
                upstream_id="",
                status="completed",
                message="",
                input_parameters={"marker": marker},
                output_parameters={"value": marker},
                output_parameter_names=["value"],
                note={},
                figure_path=[],
                start_at=datetime(2026, 1, 1, tzinfo=UTC),
                end_at=datetime(2026, 1, 1, tzinfo=UTC),
                elapsed_time=None,
                task_type="coupling" if "-" in qid else "qubit",
                system_info=SystemInfoModel(),
                execution_id=f"exec-{project_id}",
                tags=[],
                qid=qid,
            ).insert()

    def test_same_chip_and_qubit_in_two_projects_do_not_mix(self, init_db):
        self._seed("proj-a", 1.0)
        self._seed("proj-b", 2.0)
        service = AgentRuntime()
        config = AgentConfig(
            enabled=True,
            model=ModelConfig(provider="openai", name="gpt-4.1"),
            task_chat=TaskChatConfig(multimodal=False),
        )

        for project_id, marker in (("proj-a", 1.0), ("proj-b", 2.0)):
            qubit = service.build_task_context(
                project_id=project_id,
                task_name="CheckZX90",
                chip_id="chip-1",
                qid="0",
                task_id="task-0",
                image_base64=None,
                config=config,
            ).context
            coupling = service.build_task_context(
                project_id=project_id,
                task_name="CheckZX90",
                chip_id="chip-1",
                qid="0-1",
                task_id="task-0-1",
                image_base64=None,
                config=config,
            ).context

            assert qubit.qubit_params == {"f01": marker}
            assert qubit.input_parameters == {"marker": marker}
            assert [h["execution_id"] for h in qubit.history_results] == [f"exec-{project_id}"]
            assert coupling.coupling_params == {"0-1": {"zx_rate": marker}}
            assert [h["execution_id"] for h in coupling.history_results] == [f"exec-{project_id}"]

        unknown = service.build_task_context(
            project_id="proj-c",
            task_name="CheckZX90",
            chip_id="chip-1",
            qid="0",
            task_id="task-0",
            image_base64=None,
            config=config,
        ).context
        assert unknown.qubit_params == {}
        assert unknown.input_parameters == {}
        assert unknown.history_results == []
