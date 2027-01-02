"""A calibration spec run on Workflow Core V2 keeps the V1 runtime's lifecycle and records.

The run goes through the real ``CalibrationRuntime`` lifecycle (reservation, run identity,
one owned Execution per segment or barrier, transform Executions, the reservation
released) on an in-memory Execution repository, and V1's task runner records each task
result on an in-memory history. Only the hardware is fake.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast

import pytest
from typing_extensions import override

from qdash.api.services.calibration_session.workflow_overview import build_workflow_overview
from qdash.api.services.execution.graph import build_execution_graph
from qdash.api.services.flow.plan_preview import build_execution_plan
from qdash.common.execution_resources import UNCONFIRMED_WORKERS_NOTE_KEY
from qdash.common.mux_mapping import MuxMapping, MuxMappingSnapshot
from qdash.datamodel.calibration_spec import CalibrationSpec, CalibrationSpecTargets, step_id
from qdash.datamodel.step_record import NOTE_FILTER_RESULTS
from qdash.plugin_sdk import (
    BatchCapability,
    OutputParameterSpec,
    RunParameterSpec,
    RunResult,
    TopologyView,
)
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    InMemoryCalibrationStateStore,
    MongoCalibrationStateStore,
)
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.execution import InMemoryExecutionRepository
from qdash.repository.run_ledger import NOTE_RUN_KEY, NOTE_SESSION_KEY
from qdash.repository.task_result_history import TaskGraphRow
from qdash.workflow.backends import registry as backend_registry
from qdash.workflow.execution import dask_cluster as dask_runner
from qdash.workflow.execution.call_results import NOT_MUX_REPRESENTATIVE, call_results
from qdash.workflow.execution.dask_executor import WorkerResources
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.segment_runner import NOTE_RUNTIME_KEY, TARGET_PLAN_NOTE_KEY
from qdash.workflow.execution.session import HistoryTaskResultProvider
from qdash.workflow.execution.settings import GitHubPolicy, RuntimeSettings, WorkerLease, WorkerSpec
from qdash.workflow.execution.task.context import TaskRunContext
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.service import run_identity, runs, spec_runner
from qdash.workflow.service.barriers import ConfigureAll
from qdash.workflow.service.barriers.bringup import processed_qids
from qdash.workflow.service.calibration_session import CalibrationSession
from qdash.workflow.service.results import (
    FilterResult,
    OneQubitResult,
    TwoQubitResult,
    normalize_metric_value,
)
from qdash.workflow.service.runtime import CalibrationRuntime, RuntimeRepositories
from qdash.workflow.service.spec_conversion import build_barrier_step, calibration_plan
from qdash.workflow.service.spec_runner import (
    NOTE_SEGMENT_KEY,
    SpecRunOptions,
    SpecRunOutcome,
    run_spec_steps,
)
from qdash.workflow.service.worker_factory import RuntimeWorkerFactory

from ..context_helpers import grant_all_contexts
from ..core.fakes import (
    FREQ,
    CheckAmplitude,
    CheckFreq,
    Echo,
    FakeBackend,
    FakeTask,
    MuxScan,
    ReadsReadout,
    RefineFreq,
    store_unreadable,
)
from ..execution.test_session import CHIP, PROJECT, TASKS, USER, History
from ..planning.test_graph import TimedCR
from ._spec_runner_fakes import RejectsThree, configuration_mode
from .test_calib_session import (
    CancelledRun,
    FakeExecutionRepository,
    IncrementingExecutionCounterRepository,
    MockExecutionLockRepository,
    MockGitHubIntegration,
    TerminationSignal,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Mapping

    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.plugin_sdk import BaseBackend, PostProcessResult
    from qdash.workflow.execution.config import ExecutionConfig
    from qdash.workflow.service.barriers.context import StepContext

BACKEND = "specparity"
QUBITS = ["0", "1", "2", "3"]
RISING = {qid: 5.0 + int(qid) / 10 for qid in QUBITS}
"""Frequencies rising with the qubit ID: a CR runs from qubit i to i + 1."""
LIFECYCLE = "qdash.workflow.service.execution_lifecycle"
IDENTITY = {NOTE_SESSION_KEY: "session-1", NOTE_RUN_KEY: "run-1"}
TOPOLOGY = TopologyView(
    qubits=tuple(QUBITS),
    couplings=tuple(
        pair for i in range(3) for pair in ((str(i), str(i + 1)), (str(i + 1), str(i)))
    ),
)


SESSIONS: list[tuple[str, int, str]] = []
"""What every :class:`ParityBackend` did, in order: ``(event, backend id, its mode)``."""


class _Logged(list[Any]):
    """A backend's events, each also logged to :data:`SESSIONS` with its backend."""

    def __init__(self, backend: ParityBackend) -> None:
        super().__init__()
        self.backend = backend

    @override
    def append(self, event: Any) -> None:
        super().append(event)
        SESSIONS.append((event[0], id(self.backend), self.backend.mode))


class ParityBackend(FakeBackend):
    """The fake backend under the run's backend name, built for the configuration mode of
    its session config; it logs its sessions and measurements to :data:`SESSIONS`."""

    def __init__(self, config: Any = None) -> None:
        super().__init__()
        self.mode = configuration_mode(config)
        self.events = _Logged(self)

    @override
    def disconnect(self) -> None:
        self.events.append(("disconnect",))


def connected_at_once(log: list[tuple[str, int, str]]) -> int:
    """The most backends connected at once, from a log of their sessions."""
    connected: set[int] = set()
    most = 0
    for event, backend, _mode in log:
        if event == "connect":
            connected.add(backend)
            most = max(most, len(connected))
        elif event == "disconnect":
            connected.discard(backend)
    return most


class AmpRejectsThree(CheckAmplitude):
    """An amplitude check (it reads the frequency) whose fit fails on qubit 3."""

    name = "AmpRejectsThree"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid == "3":
            return self.reject("fit failed on 3")
        return super().postprocess(backend, qid, run_result)


class TriggerFailsThree(FakeTask):
    """A setup call that reads no calibration and fails on qubit 3."""

    name = "TriggerFailsThree"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "trigger_level": OutputParameterSpec()
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("run", self.name, qid))
        return RunResult(raw_result=1.0)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid == "3":
            return self.reject("no trigger on 3")
        return self.accept(outputs={"trigger_level": run_result.raw_result})


PARITY_TASKS = {
    **TASKS,
    "TimedCR": TimedCR,
    "RejectsThree": RejectsThree,
    "CheckAmplitude": CheckAmplitude,
    "AmpRejectsThree": AmpRejectsThree,
    "TriggerFailsThree": TriggerFailsThree,
    "RefineFreq": RefineFreq,
    "Echo": Echo,
}


class GraphHistory(History):
    """The in-memory task history, keeping each result's graph row by its Execution."""

    def __init__(self) -> None:
        super().__init__()
        self.graph_rows: dict[str, tuple[str, TaskGraphRow]] = {}

    @override
    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        super().save(task, execution_model)
        self.graph_rows[task.task_id] = (
            execution_model.execution_id,
            TaskGraphRow(
                task_id=task.task_id,
                name=task.name,
                qid=getattr(task, "qid", ""),
                status=task.status.value,
                upstream_id=task.upstream_id or None,
                invocation=task.invocation,
                start_at=task.start_at,
                end_at=task.end_at,
            ),
        )

    def rows(self, execution_id: str | None = None) -> list[TaskGraphRow]:
        return [
            row
            for owner, row in self.graph_rows.values()
            if execution_id is None or owner == execution_id
        ]


class InMemoryRunner:
    """V1's ``ExecutionRunner`` on the lab's Execution repository: the Execution, a real
    task context, and a fake backend for the barrier steps it runs."""

    def __init__(self, lab: Lab, config: ExecutionConfig, **_: Any) -> None:
        self.lab, self.config = lab, config
        self.record: ExecutionRecord | None = None
        self.context: TaskRunContext | None = None
        self.backend = FakeBackend()

    def initialize(self) -> None:
        config = self.config
        for directory in ("task", "fig", "calib"):
            (Path(config.calib_data_path) / directory).mkdir(parents=True, exist_ok=True)
        record = ExecutionRecord.create(
            username=config.username,
            execution_id=config.execution_id,
            calib_data_path=config.calib_data_path,
            chip_id=config.chip_id,
            name=config.flow_name or "Python Flow Execution",
            tags=config.tags,
            note=config.note,
            project_id=config.project_id,
            repository=self.lab.executions,
            backend=config.backend_name,
            qids=config.qids,
        )
        record.save()
        record.start()
        self.record = record
        self.context = TaskRunContext(
            username=config.username,
            execution_id=config.execution_id,
            qids=config.qids,
            calib_dir=config.calib_data_path,
        )
        self.lab.connections.append((config.execution_id, config.connect_backend))

    @property
    def current_execution_record(self) -> ExecutionRecord | None:
        return self.record

    def adopt_execution_record(self, record: ExecutionRecord | None) -> None:
        self.record = record

    @property
    def current_task_context(self) -> TaskRunContext | None:
        return self.context

    @property
    def current_backend(self) -> FakeBackend:
        return self.backend

    def forget_distributed_runs(self, *args: Any) -> None:
        """Barrier steps here run no distributed MUX task."""


@dataclass
class Lab:
    """The in-memory Execution repository, calibration store, history and backend of a
    V2 run, and what its barrier steps did."""

    root: Path
    executions: InMemoryExecutionRepository = field(default_factory=InMemoryExecutionRepository)
    store: InMemoryCalibrationStateStore = field(default_factory=InMemoryCalibrationStateStore)
    history: GraphHistory = field(default_factory=GraphHistory)
    backend: ParityBackend = field(default_factory=ParityBackend)
    lock: MockExecutionLockRepository = field(default_factory=MockExecutionLockRepository)
    counter: IncrementingExecutionCounterRepository = field(
        default_factory=lambda: IncrementingExecutionCounterRepository(1)
    )
    configured: list[tuple[str | None, list[str]]] = field(default_factory=list)
    connections: list[tuple[str, bool]] = field(default_factory=list)

    def __post_init__(self) -> None:
        for qid, value in RISING.items():
            target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
            self.store.seed(target, {FREQ: {"value": value, "unit": ""}})
        for coupling in ("0-1", "1-2", "2-3"):
            self.store.seed(CalibrationTarget(PROJECT, CHIP, coupling, "coupling"), {})

    def spoil_amplitude(self, qid: str) -> None:
        store_unreadable(self.store, CalibrationTarget(PROJECT, CHIP, qid, "qubit"), "amplitude")

    def repositories(self) -> RuntimeRepositories:
        return RuntimeRepositories(
            lock_repo=self.lock,
            counter_repo=self.counter,
        )

    def runtime(self, **settings: Any) -> CalibrationRuntime:
        return CalibrationRuntime(
            settings_of(**settings),
            repositories=self.repositories(),
            mux_mapping=MuxMapping.from_groups({0: ["0", "1"], 1: ["2", "3"]}),
        )

    def options(self, **overrides: Any) -> SpecRunOptions:
        resources = WorkerResources(
            backend=self.backend,
            state_store=self.store,
            history=TaskHistoryRecorder(self.history, InMemoryChipHistoryRepository(), None),
            task_registry=PARITY_TASKS,
        )
        fields: dict[str, Any] = {
            "in_process": True,
            "max_workers": 2,
            "resources": resources,
            "topology": TOPOLOGY,
        }
        return SpecRunOptions(**{**fields, **overrides})

    def execution_ids(self) -> list[str]:
        """Every Execution opened, oldest first."""
        return list(self.executions._executions)

    def execution(self, execution_id: str) -> ExecutionModel:
        found = self.executions.find_by_id(execution_id)
        assert found is not None, execution_id
        return found


def plan_digest_of(spec: CalibrationSpec) -> str:
    plan = calibration_plan(spec, task_parameters={}, default_run_parameters={})
    return plan["digest"]


def settings_of(**overrides: Any) -> RuntimeSettings:
    values: dict[str, Any] = {
        "username": USER,
        "chip_id": CHIP,
        "project_id": PROJECT,
        "backend_name": BACKEND,
        "flow_name": "nightly",
        "github": GitHubPolicy.disabled(),
    }
    return RuntimeSettings(**{**values, **overrides})


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Lab]:
    """The run's environment: everything V1's lifecycle reaches is in memory."""
    found = Lab(tmp_path)
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path / "calib"))
    monkeypatch.setattr(backend_registry, "_registered", dict(backend_registry._registered))
    backend_registry.register_backend(BACKEND, ParityBackend)
    monkeypatch.setattr(f"{LIFECYCLE}.ExecutionRunner", partial(InMemoryRunner, found))
    monkeypatch.setattr(f"{LIFECYCLE}.GitHubIntegration", MockGitHubIntegration)
    monkeypatch.setattr(
        "qdash.workflow.service.publication.GitHubIntegration",
        MockGitHubIntegration,
    )
    for collaborator in (
        "finalize_stale_running_tasks",
        "finalize_tasks_on_cancel",
        "publish_chip_history",
        "push_to_github_if_configured",
    ):
        monkeypatch.setattr(f"{LIFECYCLE}.{collaborator}", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "qdash.workflow.execution.config.ExecutionRecord",
        SimpleNamespace(
            create=lambda **kwargs: ExecutionRecord.create(**kwargs, repository=found.executions)
        ),
    )
    # No API reservation to adopt: every Execution mints its own ID.
    monkeypatch.setattr(
        "qdash.repository.MongoExecutionRepository", lambda: FakeExecutionRepository(None)
    )
    monkeypatch.setattr(run_identity, "calibration_note", lambda **kwargs: dict(IDENTITY))
    monkeypatch.setattr(run_identity, "read_flow_run_id_from_context", lambda: "flow-1")
    monkeypatch.setattr(
        "qdash.dbmodel.hardware.chip.ChipDocument.find_one",
        lambda *args, **kwargs: SimpleNamespace(run=lambda: SimpleNamespace(topology_id=None)),
    )

    def configure(self: ConfigureAll, session: Any, targets: Any, ctx: StepContext) -> Any:
        found.configured.append((session.execution_id, list(ctx.candidate_qids)))
        options = CalibrationWriteOptions(username=USER, source="workflow")
        for qid in ctx.candidate_qids:
            target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
            found.store.apply_parameters(target, {"bias": {"value": 0.25, "unit": ""}}, options)
        return ctx

    monkeypatch.setattr(ConfigureAll, "execute", configure)
    TimedCR.DELAYS.clear()
    SESSIONS.clear()
    yield found
    TimedCR.DELAYS.clear()
    SESSIONS.clear()


PIPELINE: dict[str, Any] = {
    "spec_version": 4,
    "targets": {"qids": QUBITS},
    "steps": [
        {"type": "ConfigureAll"},
        {
            "type": "OneQubit",
            "step_id": "freq",
            "tasks": [
                {"name": "CheckFreq", "call_id": "coarse"},
                {"name": "RejectsThree", "call_id": "fine", "run": {"detuning": 0.001}},
                {"name": "CheckFreq", "call_id": "after", "run": {"detuning": 0.002}},
            ],
        },
        {"type": "FilterByStatus", "step": "freq"},
        {
            "type": "FilterByMetric",
            "step": "freq",
            "call_id": "coarse",
            "metric": FREQ,
            "threshold": 5.05,
        },
        {
            "type": "TwoQubit",
            "step_id": "cr",
            "target_planner": "qubex-cr",
            "tasks": [{"name": "TimedCR", "update_calibration_parameters": False}],
        },
        {
            "type": "TwoQubit",
            "step_id": "zx",
            "targets_from": "cr",
            "tasks": [{"name": "TimedCR", "call_id": "zx", "update_calibration_parameters": False}],
        },
        {
            "type": "OneQubit",
            "step_id": "manual",
            "rounds": [["1"], ["2"]],
            "tasks": [{"name": "CheckAmplitude"}],
        },
    ],
}


def run_pipeline(
    lab: Lab,
    raw: dict[str, Any] = PIPELINE,
    *,
    runtime: CalibrationRuntime | None = None,
    **options: Any,
) -> Any:
    spec = CalibrationSpec.model_validate(raw)
    runtime = runtime if runtime is not None else lab.runtime()
    outcome = run_spec_steps(runtime, spec, options=lab.options(**options))
    return SimpleNamespace(spec=spec, runtime=runtime, results=outcome.results, outcome=outcome)


def test_a_spec_runs_with_v1_executions_results_and_records(lab: Lab) -> None:
    run = run_pipeline(lab)
    results, runtime = run.results, run.runtime

    # The run's result, as V1 returns it.
    assert results["candidate_qids"] == ["1", "2"]
    assert results["candidate_couplings"] == []
    filters = results["filters"]
    assert [type(f) for f in filters] == [FilterResult, FilterResult]
    assert set(results["steps"]) == {"freq", "cr", "zx", "manual"}
    assert [(f.input_qids, f.output_qids, f.filter_criteria) for f in filters] == [
        (QUBITS, ["0", "1", "2"], "freq: status == success"),
        (["0", "1", "2"], ["1", "2"], f"freq.coarse: {FREQ} >= 5.05"),
    ]
    assert [set(f.excluded_reasons) for f in filters] == [{"3"}, {"0"}]
    assert "transforms" not in results
    freq = results["steps"]["freq"]
    assert isinstance(freq, OneQubitResult)
    assert freq.successful_qids() == ["0", "1", "2"] and freq.failed_qids() == ["3"]
    failed = freq.get_qubit("3")
    assert failed is not None
    calls = failed.raw["calls"]
    assert [(c["call_id"], c["status"]) for c in calls] == [
        ("coarse", "success"),
        ("fine", "failed"),
        ("after", "skipped"),
    ]
    assert calls[1]["error"] and calls[1]["task_id"]
    assert calls[2] == {
        "call_id": "after",
        "name": "CheckFreq",
        "status": "skipped",
        "reason": "stopped_after_failure",
        "after_call_id": "fine",
    }
    assert freq.get_qubit("1") is not None
    assert freq.filter_by_call_metric("coarse", FREQ, 5.05) == ["1", "2", "3"]
    for key in ("cr", "zx"):
        two_qubit = results["steps"][key]
        assert isinstance(two_qubit, TwoQubitResult)
        assert two_qubit.successful_couplings() == ["1-2"]
    manual = results["steps"]["manual"]
    assert isinstance(manual, OneQubitResult) and manual.successful_qids() == ["1", "2"]

    # One Execution per barrier and per calibration segment, in run order, all completed: the
    # filters share the segment they decide in, and ``cr`` is planned on what they kept.
    execution_ids = run.outcome.execution_ids
    assert list(execution_ids) == lab.execution_ids() and run.outcome.run_identity == IDENTITY
    executions = [lab.execution(eid) for eid in execution_ids]
    keys = [e.note["step_key"] for e in executions]
    assert keys == ["configure_all", "freq", "cr"]
    assert [e.note["step_kind"] for e in executions] == ["calibration"] * 3
    assert [e.status for e in executions] == ["completed"] * 3
    assert len(set(execution_ids)) == 3
    assert [e.name for e in executions] == [f"nightly_{key}" for key in keys]
    digest = plan_digest_of(run.spec)
    for execution in executions:
        assert execution.note["calibration_plan"]["digest"] == digest
        assert {k: execution.note[k] for k in IDENTITY} == IDENTITY
        assert execution.note["flow_run_id"] == "flow-1"
    # One call: its ID on every Execution, and the spec it ran on the first one only.
    assert len({e.note["workflow_call_id"] for e in executions}) == 1
    assert ["workflow_spec" in e.note for e in executions] == [True, False, False]
    recorded = CalibrationSpec.model_validate(executions[0].note["workflow_spec"])
    assert recorded.steps == run.spec.steps and recorded.targets == run.spec.targets
    segments = {e.note["step_key"]: e for e in executions if NOTE_SEGMENT_KEY in e.note}
    assert segments["freq"].note[NOTE_SEGMENT_KEY] == {
        "segment_id": "segment-1",
        "step_keys": ["freq", "filter_by_status", "filter_by_qubit_frequency"],
    }
    # The capped two-qubit steps share their segment with the manual step after them.
    assert segments["cr"].note[NOTE_SEGMENT_KEY]["step_keys"] == ["cr", "zx", "manual"]
    # Each segment keeps how it ran: its batches, their concurrency, and their workers.
    for segment in segments.values():
        runtime_note = segment.note[NOTE_RUNTIME_KEY]
        assert runtime_note["batches_executed"] >= 1
        assert runtime_note["peak_concurrency"] >= 1
        assert runtime_note["task_runs"] == 0
        assert runtime_note["worker_ids"] == []
    assert segments["freq"].note[TARGET_PLAN_NOTE_KEY]["freq"]["selected_targets"] == QUBITS
    second = segments["cr"].note[TARGET_PLAN_NOTE_KEY]
    assert second["cr"]["selected_targets"] == ["1-2"]
    assert second["zx"]["selected_targets"] == ["1-2"]
    assert "manual" not in second
    decided = segments["freq"].note[NOTE_FILTER_RESULTS]
    assert {key: record["eligible_qids"] for key, record in decided.items()} == {
        "filter_by_status": ["0", "1", "2"],
        "filter_by_qubit_frequency": ["1", "2"],
    }
    assert decided["filter_by_status"]["excluded"] == [
        {"target": "3", "reason": "freq:fine@3 failed"}
    ]
    assert decided["filter_by_qubit_frequency"]["excluded"] == [
        {"target": "0", "reason": f"metric {FREQ} = 5.0 < threshold 5.05"}
    ]
    assert NOTE_FILTER_RESULTS not in segments["cr"].note
    # A filter is no stage of its own.
    assert set(segments["freq"].note["stage_results"]) == {"freq"}
    # Each step's per-target results are its stage result in its segment's Execution.
    stages = segments["cr"].note["stage_results"]
    assert {"cr", "zx", "manual"} <= set(stages)

    # The barriers ran on the V1 step runtime, in their own Execution.
    assert lab.configured == [(lab.execution_ids()[0], QUBITS)]
    assert dict(lab.connections)[lab.execution_ids()[1]] is False
    # The reservation was held once for the whole run, under the flow run's owner as V1
    # holds it, and released at its end.
    assert lab.lock.try_lock_calls == ["flow:flow-1"]
    assert lab.lock.locked is False
    assert runtime.plan_digest is None and runtime.settings.flow_name == "nightly"


def test_every_task_result_records_its_planned_call_and_upstream(lab: Lab) -> None:
    run = run_pipeline(lab)
    digest = plan_digest_of(run.spec)
    by_call: dict[tuple[str | None, str, str], TaskGraphRow] = {}
    for row in lab.history.rows():
        assert row.invocation is not None, row
        assert row.invocation.plan_digest == digest
        by_call[row.invocation.step_id, row.invocation.call_id, row.qid] = row
    assert by_call
    coarse, fine, after = (by_call["freq", call, "1"] for call in ("coarse", "fine", "after"))
    assert fine.upstream_id == coarse.task_id and after.upstream_id == fine.task_id
    assert by_call["freq", "fine", "3"].status == "failed"
    assert ("freq", "after", "3") not in by_call
    manual = by_call["manual", "CheckAmplitude", "1"]
    assert manual.upstream_id == after.task_id
    cr = by_call["cr", "TimedCR", "1-2"].invocation
    assert cr is not None and cr.settings == {
        "run": {},
        "input": {},
        "update_calibration_parameters": False,
    }
    assert fine.invocation is not None and fine.invocation.settings is not None
    assert fine.invocation.settings["run"]["detuning"]["value"] == 0.001

    segment = lab.execution_ids()[1]
    graph = build_execution_graph(segment, lab.history.rows(segment))
    nodes = {(n.step_id, n.call_id): n for n in graph.nodes}
    assert set(nodes) == {("freq", "coarse"), ("freq", "fine"), ("freq", "after")}
    assert nodes["freq", "coarse"].qids == QUBITS and nodes["freq", "coarse"].status == "completed"
    assert (nodes["freq", "fine"].status, nodes["freq", "fine"].failed) == ("failed", 1)
    assert nodes["freq", "after"].qids == ["0", "1", "2"]
    edges = {(e.source, e.target): e.count for e in graph.edges}
    ids = {key: node.node_id for key, node in nodes.items()}
    assert edges == {
        (ids["freq", "coarse"], ids["freq", "fine"]): 4,
        (ids["freq", "fine"], ids["freq", "after"]): 3,
    }


def test_a_run_that_raises_fails_its_open_execution_and_releases_the_reservation(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.workflow.execution.session import ExecutionSession

    def broken(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("scheduler broke")

    monkeypatch.setattr(ExecutionSession, "run", broken)
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"qids": QUBITS},
            "steps": [{"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "CheckFreq"}]}],
        }
    )
    runtime = lab.runtime()

    with pytest.raises(RuntimeError, match="scheduler broke"):
        run_spec_steps(runtime, spec, options=lab.options())

    [execution_id] = lab.execution_ids()
    assert lab.execution(execution_id).status == "failed"
    assert lab.lock.locked is False


@pytest.mark.parametrize("where", ["segment", "transform"])
@pytest.mark.parametrize(
    ("error", "status"),
    [
        (RuntimeError("measurement failed"), "failed"),
        (CancelledRun("cancelled"), "cancelled"),
        # Prefect's on_cancellation and on_crashed hooks record a terminated run.
        (TerminationSignal("SIGTERM"), "running"),
    ],
    ids=["failed", "cancelled", "terminated"],
)
def test_a_run_closes_its_executions_as_it_ends_and_releases_the_reservation(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, error: BaseException, status: str, where: str
) -> None:
    from qdash.workflow.execution.session import ExecutionSession
    from qdash.workflow.service.barriers import GenerateCRSchedule

    if where == "segment":
        real_run = ExecutionSession.run
        calls: list[int] = []

        def second_segment_ends(self: Any, *args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 2:
                raise error
            return real_run(self, *args, **kwargs)

        monkeypatch.setattr(ExecutionSession, "run", second_segment_ends)
        expected = ["completed", "completed", status]
    else:

        def schedule_ends(self: Any, *args: Any, **kwargs: Any) -> Any:
            raise error

        monkeypatch.setattr(GenerateCRSchedule, "execute", schedule_ends)
        expected = ["completed", status]
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {"type": "OneQubit", "step_id": "first", "tasks": [{"name": "CheckFreq"}]},
            {"type": "ConfigureAll" if where == "segment" else "GenerateCRSchedule"},
            {"type": "OneQubit", "step_id": "last", "tasks": [{"name": "CheckAmplitude"}]},
        ],
    }
    runtime = lab.runtime()

    with pytest.raises(type(error)):
        run_pipeline(lab, raw, runtime=runtime)

    statuses = [lab.execution(eid).status for eid in lab.execution_ids()]
    # Nothing after the step that ended was opened.
    assert statuses == expected
    assert lab.lock.locked is False


def test_manual_rounds_that_miss_a_target_stop_the_run_before_it_reserves(lab: Lab) -> None:
    from qdash.common.manual_rounds import ManualRoundsError

    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {
                "type": "OneQubit",
                "step_id": "rounds",
                "rounds": [["0"], ["1"]],
                "tasks": [{"name": "CheckFreq"}],
            },
        ],
    }
    runtime = lab.runtime()

    with pytest.raises(ManualRoundsError, match="current qubits 2, 3 are in no round"):
        run_pipeline(lab, raw, runtime=runtime)

    assert lab.execution_ids() == []
    assert lab.lock.try_lock_calls == []


def test_a_cr_schedule_does_not_put_off_the_check_of_manual_rounds(lab: Lab) -> None:
    """A CR schedule chooses couplings, never qubits, so the rounds are still known wrong."""
    from qdash.common.manual_rounds import ManualRoundsError

    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {"type": "ConfigureAll"},
            {"type": "GenerateCRSchedule"},
            {"type": "OneQubit", "rounds": [["0"], ["1"]], "tasks": [{"name": "CheckFreq"}]},
        ],
    }
    runtime = lab.runtime()

    with pytest.raises(ManualRoundsError, match="current qubits 2, 3 are in no round"):
        run_pipeline(lab, raw, runtime=runtime)

    assert lab.execution_ids() == []
    assert lab.configured == []
    assert lab.lock.try_lock_calls == []


@pytest.mark.parametrize(
    "keep",
    [
        {"type": "FilterByStatus", "step": "freq"},
        {
            "type": "FilterByMetric",
            "step": "freq",
            "call_id": "CheckFreq",
            "metric": FREQ,
            "threshold": 0.0,
        },
    ],
    ids=["status", "metric"],
)
@pytest.mark.parametrize("placed", ["one_segment", "other_policy", "apart"])
def test_manual_rounds_after_a_filter_run_on_what_it_kept(
    lab: Lab, keep: dict[str, Any], placed: str
) -> None:
    """The filter drops qubit 3, which only the run itself can tell. In the filter's own
    segment, or one split from it by the steps' policies alone, the rounds leave it out; after
    a hardware barrier they must name what is left."""
    apart = placed == "apart"
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {
                "type": "OneQubit",
                "step_id": "freq",
                "scheduling_policy": "round" if placed == "other_policy" else None,
                "tasks": [{"name": "RejectsThree", "call_id": "CheckFreq"}],
            },
            keep,
            *([{"type": "ConfigureAll"}] if apart else []),
            {
                "type": "OneQubit",
                "step_id": "rounds",
                "rounds": [["0", "2"], ["1", "3"]],
                "tasks": [{"name": "CheckFreq"}],
            },
        ],
    }
    if apart:
        with pytest.raises(ValueError, match=r"'rounds': its manual rounds run qubits \['3'\]"):
            run_pipeline(lab, raw)
        assert len(lab.execution_ids()) == 2
    else:
        rounds = run_pipeline(lab, raw).results["steps"]["rounds"]
        # Qubit 3 did not fail the step: it has no result there.
        assert rounds.all_qids() == rounds.successful_qids() == ["0", "1", "2"]
        assert len(lab.execution_ids()) == (2 if placed == "other_policy" else 1)
    assert len(lab.lock.try_lock_calls) == 1
    assert lab.lock.locked is False


@pytest.mark.parametrize("after_filter", [False, True])
def test_an_unknown_scheduling_policy_stops_the_run_before_it_reserves(
    lab: Lab, after_filter: bool
) -> None:
    before = [amplitude("before"), {"type": "FilterByStatus"}] if after_filter else []
    steps = [*before, amplitude("late", scheduling_policy="fastest")]
    raw = {"spec_version": 4, "targets": {"qids": QUBITS}, "steps": steps}
    runtime = lab.runtime()

    with pytest.raises(ValueError, match=r"Unknown scheduling policy 'fastest'"):
        run_pipeline(lab, raw, runtime=runtime)

    assert lab.execution_ids() == [] and lab.backend.events == []
    assert lab.lock.try_lock_calls == []


def test_each_execution_notes_the_policy_that_ordered_it(lab: Lab) -> None:
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            amplitude("rounds", scheduling_policy="round"),
            amplitude("serial", scheduling_policy="serial"),
            amplitude("by_mux", scheduling_policy="mux_first"),
            amplitude("default"),
        ],
    }

    results = run_pipeline(lab, raw).results

    assert all(step.successful_qids() == QUBITS for step in results["steps"].values())
    notes = [lab.execution(execution_id).note for execution_id in lab.execution_ids()]
    assert [note["step_key"] for note in notes] == ["rounds", "serial", "by_mux", "default"]
    for note, policy in zip(notes, ["round", "serial", "mux_first", "wavefront"], strict=True):
        assert note["scheduling_policy"] == policy
        assert note[NOTE_RUNTIME_KEY]["scheduling_policy"] == policy
    assert notes[1][NOTE_RUNTIME_KEY]["peak_concurrency"] == 1
    assert all(
        note[NOTE_RUNTIME_KEY]["status_counts"] == {"succeeded": len(QUBITS)} for note in notes
    )
    # Each says why it is an Execution of its own.
    boundaries = [note[NOTE_SEGMENT_KEY].get("boundary") for note in notes]
    assert boundaries == [None, "policy", "policy", "policy"]


def _preview(*steps: dict[str, Any]) -> list[Any]:
    """The steps the execution preview reads from a saved flow that builds ``steps``."""

    def source(step: dict[str, Any]) -> str:
        fields = {name: value for name, value in step.items() if name not in ("type", "tasks")}
        written = [f"{name}={value!r}" for name, value in fields.items()]
        if "tasks" in step:
            calls = ", ".join(f"TaskCall(name={call['name']!r})" for call in step["tasks"])
            written.append(f"tasks=[{calls}]")
        return f"{step['type']}({', '.join(written)})"

    code = (
        "from prefect import flow\nfrom qdash.calibration import *\n"
        "from qdash.workflow import CalibrationSession, resolve_calib_context\n"
        "@flow\ndef my_flow(username, chip_id):\n"
        "    session = CalibrationSession.from_context(resolve_calib_context(username, chip_id))\n"
        f"    session.run(QubitTargets({QUBITS!r}), steps=[{', '.join(map(source, steps))}])\n"
    )
    plan = build_execution_plan(
        flow_name="my_flow",
        chip_id=CHIP,
        updated_at=datetime(2026, 11, 1, tzinfo=UTC),
        code=code,
        function_name="my_flow",
        parameters={},
        chip_model=lambda: pytest.fail("no step has manual rounds to check"),
    )
    assert plan.status == "resolved", plan.reason
    return list(plan.runs[0].steps)


@pytest.mark.parametrize(
    ("policies", "segments"),
    [
        ((None, None, None), [(None, "wavefront", 4)]),
        (("mux_first", "mux_first", None), [(None, "mux_first", 3), ("policy", "wavefront", 1)]),
        (
            ("round", "serial", "mux_first"),
            [(None, "round", 2), ("policy", "serial", 1), ("policy", "mux_first", 1)],
        ),
    ],
)
def test_the_preview_the_workflow_graph_and_the_record_agree_on_policies_and_boundaries(
    lab: Lab,
    policies: tuple[str | None, ...],
    segments: list[tuple[str | None, str, int]],
) -> None:
    first, second, third = (
        amplitude(name, **({} if policy is None else {"scheduling_policy": policy}))
        for name, policy in zip(("first", "second", "third"), policies, strict=True)
    )
    steps = [first, {"type": "FilterByStatus"}, second, third]
    raw = {"spec_version": 4, "targets": {"qids": QUBITS}, "steps": steps}

    previewed = _preview(*steps)
    planned = build_workflow_overview(
        CalibrationSpec.model_validate(raw).model_dump(mode="json"), [], {}
    )
    results = run_pipeline(lab, raw).results

    shown: list[list[Any]] = []
    for step in previewed:
        if step.boundary is not None or not shown:
            shown.append([step.boundary, step.scheduling_policy, 0])
        shown[-1][2] += 1
    assert [tuple(segment) for segment in shown] == segments
    assert planned is not None
    assert [(s.boundary, s.scheduling_policy, len(s.steps)) for s in planned.segments] == segments
    notes = [
        note
        for execution_id in lab.execution_ids()
        if NOTE_SEGMENT_KEY in (note := lab.execution(execution_id).note)
    ]
    assert [
        (
            note[NOTE_SEGMENT_KEY].get("boundary"),
            note["scheduling_policy"],
            len(note[NOTE_SEGMENT_KEY]["step_keys"]),
        )
        for note in notes
    ] == segments
    assert [note[NOTE_RUNTIME_KEY]["sessions_recreated"] for note in notes] == [0] * len(notes)
    assert all(
        results["steps"][key].successful_qids() == QUBITS for key in ("first", "second", "third")
    )


@pytest.mark.parametrize("after_filter", [False, True])
def test_a_configure_all_of_an_unknown_mux_stops_the_run_before_it_reserves(
    lab: Lab, after_filter: bool
) -> None:
    from qdash.common.mux_mapping import MuxMappingError

    configure = {"type": "ConfigureAll", "mux_ids": [0, 9]}
    measure = {"type": "OneQubit", "tasks": [{"name": "CheckFreq"}]}
    steps = [measure, {"type": "FilterByStatus"}, configure] if after_filter else [configure]
    raw = {"spec_version": 4, "targets": {"qids": QUBITS}, "steps": steps}
    runtime = lab.runtime()

    with pytest.raises(MuxMappingError, match=r"MUX IDs \[9\] are not defined"):
        run_pipeline(lab, raw, runtime=runtime)

    assert lab.execution_ids() == []
    assert lab.lock.try_lock_calls == []


@pytest.mark.parametrize("known_by", ["topology", "records", "mux_mapping"])
def test_a_listed_qubit_the_chip_does_not_have_stops_the_run_before_it_reserves(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, known_by: str
) -> None:
    """The records hold qubit 9 in the last case, but the chip's MUX mapping does not."""
    from qdash.workflow.service import round_checks

    recorded = {*QUBITS, "9"} if known_by == "mux_mapping" else set(QUBITS)
    monkeypatch.setattr(round_checks, "chip_qubit_ids", lambda project, chip: recorded)
    options = {} if known_by == "topology" else {"topology": None}
    raw = {
        "spec_version": 4,
        "targets": {"qids": ["0", "9"]},
        "steps": [{"type": "OneQubit", "tasks": [{"name": "CheckFreq"}]}],
    }
    runtime = lab.runtime()

    with pytest.raises(ValueError, match=r"Qubits not found on chip .*: \['9'\]"):
        run_pipeline(lab, raw, runtime=runtime, **options)

    assert lab.execution_ids() == []
    assert lab.lock.try_lock_calls == []


CR_CALL = {"name": "TimedCR", "update_calibration_parameters": False}


ONE_WAY = TopologyView(qubits=tuple(QUBITS), couplings=(("0", "1"), ("2", "3")))
"""A chip recording each of its couplings in one direction only."""


@pytest.mark.parametrize("source", ["topology", "records"])
def test_a_listed_pair_the_chip_does_not_record_in_that_direction_is_refused(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """Planning sees each coupling both ways, but a listed pair runs as written: 1-0 is no
    coupling of a chip that records only 0-1, and the run stops before it reserves."""
    from qdash.workflow.service import round_checks

    monkeypatch.setattr(round_checks, "chip_coupling_ids", lambda project, chip: {"0-1", "2-3"})
    options = {"topology": ONE_WAY} if source == "topology" else {"topology": None}
    raw = {
        "spec_version": 4,
        "targets": {"pairs": [["0", "1"], ["1", "0"]]},
        "steps": [{"type": "TwoQubit", "step_id": "cr", "tasks": [CR_CALL]}],
    }
    runtime = lab.runtime()

    with pytest.raises(ValueError, match=r"Coupling pairs not found on chip .*\['1-0'\]"):
        run_pipeline(lab, raw, runtime=runtime, **options)

    assert lab.execution_ids() == []
    assert lab.lock.try_lock_calls == [] and lab.lock.locked is False
    assert not [e for e in lab.backend.events if e[:2] == ("start", "cr")]


def test_a_listed_pair_in_its_recorded_direction_runs(lab: Lab) -> None:
    raw = {
        "spec_version": 4,
        "targets": {"pairs": [["0", "1"]]},
        "steps": [{"type": "TwoQubit", "step_id": "cr", "tasks": [CR_CALL]}],
    }

    run = run_pipeline(lab, raw, topology=ONE_WAY)

    cr = run.results["steps"]["cr"]
    assert isinstance(cr, TwoQubitResult) and cr.successful_couplings() == ["0-1"]


def _cr_spans(lab: Lab) -> dict[str, tuple[float, float]]:
    """When each coupling's TimedCR started and ended."""
    starts = {e[2]: e[3] for e in lab.backend.events if e[:2] == ("start", "cr")}
    ends = {e[2]: e[3] for e in lab.backend.events if e[:2] == ("end", "cr")}
    return {pair: (starts[pair], ends[pair]) for pair in starts}


def _overlap(spans: dict[str, tuple[float, float]]) -> int:
    """The most couplings that ran at once."""
    edges = sorted(
        [(start, 1) for start, _ in spans.values()] + [(end, -1) for _, end in spans.values()]
    )
    running = most = 0
    for _, step in edges:
        running += step
        most = max(most, running)
    return most


def test_two_qubit_pairs_run_together_unless_a_cap_holds_them_apart(lab: Lab) -> None:
    """Disjoint pairs on different MUXes run at once; a cap of one runs them apart."""
    TimedCR.DELAYS.update({"0-1": 0.2, "2-3": 0.2})
    raw = {
        "spec_version": 4,
        "targets": {"pairs": [["0", "1"], ["2", "3"]]},
        "steps": [{"type": "TwoQubit", "step_id": "cr", "tasks": [CR_CALL]}],
    }

    run_pipeline(lab, raw)
    free = _cr_spans(lab)
    lab.backend.events.clear()
    capped = {**raw, "steps": [{**raw["steps"][0], "max_parallel_ops": 1}]}
    run_pipeline(lab, capped)

    assert sorted(free) == ["0-1", "2-3"] and _overlap(free) == 2
    assert _overlap(_cr_spans(lab)) == 1


def test_a_cr_schedule_s_groups_and_cap_hold_for_the_two_qubit_step_after_it(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GenerateCRSchedule(max_parallel_ops=1) puts each pair in a group of its own: the
    automatic two-qubit step after it runs them group after group, never together."""
    from qdash.plugin_sdk import TargetPlan
    from qdash.workflow.planning import pair_planning

    monkeypatch.setattr(
        pair_planning,
        "plan_pairs",
        lambda **kwargs: TargetPlan(selected_targets=("0-1", "2-3")),
    )
    TimedCR.DELAYS.update({"0-1": 0.2, "2-3": 0.2})
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {"type": "GenerateCRSchedule", "max_parallel_ops": 1},
            {"type": "TwoQubit", "step_id": "cr", "tasks": [CR_CALL]},
        ],
    }

    run = run_pipeline(lab, raw)

    cr = run.results["steps"]["cr"]
    assert isinstance(cr, TwoQubitResult) and sorted(cr.successful_couplings()) == ["0-1", "2-3"]
    spans = _cr_spans(lab)
    assert sorted(spans) == ["0-1", "2-3"] and _overlap(spans) == 1
    noted = [lab.execution(eid).note for eid in lab.execution_ids()]
    [plan] = [n[TARGET_PLAN_NOTE_KEY]["cr"] for n in noted if TARGET_PLAN_NOTE_KEY in n]
    assert plan["ordering_groups"] == [["0-1"], ["2-3"]]


@pytest.mark.parametrize(
    ("targets", "before", "fields", "expected"),
    [
        # The identity planner runs every chip coupling among the run's qubits, whether it
        # is the default or named.
        ({"qids": QUBITS}, [], {}, ["0-1", "1-2", "2-3"]),
        ({"qids": QUBITS}, [], {"target_planner": "identity"}, ["0-1", "1-2", "2-3"]),
        ({"qids": QUBITS}, [], {"target_planner": "qubex-cr"}, ["0-1", "1-2", "2-3"]),
        # Coupling targets run exactly their pairs, in their direction.
        ({"pairs": [["1", "0"], ["3", "2"]]}, [], {}, ["1-0", "3-2"]),
        # A CR schedule a barrier made gives the later step its pairs.
        ({"qids": QUBITS}, [{"type": "GenerateCRSchedule"}], {}, ["2-1"]),
    ],
    ids=["identity", "named_identity", "qubex_cr", "pairs", "cr_schedule"],
)
def test_a_two_qubit_step_runs_the_pairs_v1_would(
    lab: Lab,
    monkeypatch: pytest.MonkeyPatch,
    targets: dict[str, Any],
    before: list[dict[str, Any]],
    fields: dict[str, Any],
    expected: list[str],
) -> None:
    from qdash.plugin_sdk import TargetPlan
    from qdash.workflow.planning import pair_planning

    # The barrier's planner picks one pair against the default direction.
    monkeypatch.setattr(
        pair_planning, "plan_pairs", lambda **kwargs: TargetPlan(selected_targets=("2-1",))
    )
    raw = {
        "spec_version": 4,
        "targets": targets,
        "steps": [*before, {"type": "TwoQubit", "step_id": "cr", "tasks": [CR_CALL], **fields}],
    }

    run = run_pipeline(lab, raw)

    cr = run.results["steps"]["cr"]
    assert isinstance(cr, TwoQubitResult)
    assert sorted(cr.successful_couplings()) == expected
    noted = [lab.execution(eid).note for eid in lab.execution_ids()]
    plans = [note[TARGET_PLAN_NOTE_KEY]["cr"] for note in noted if TARGET_PLAN_NOTE_KEY in note]
    assert [sorted(plan["selected_targets"]) for plan in plans] == [expected]


def test_custom_runtime_steps_are_refused() -> None:
    from qdash.datamodel.task_call import TaskCall
    from qdash.workflow.service.barriers import OneQubit as RuntimeOneQubit
    from qdash.workflow.service.spec_conversion import validated_steps

    custom = RuntimeOneQubit(tasks=[TaskCall(name="CheckFreq")], execution_mode="parallel_batch")
    with pytest.raises(ValueError, match="have no spec to lower"):
        validated_steps([custom])


# --- CalibrationSession.run and the calibration run flow -----------------------------


def open_contexts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Grant every context, on the lab's backend."""
    grant_all_contexts(monkeypatch)
    monkeypatch.setattr("qdash.common.config.plugins.get_available_backends", lambda: (BACKEND,))


def _session_run(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, note: dict[str, Any] | None = None
) -> tuple[Any, dict[str, Any]]:
    """``CalibrationSession.run`` of a short spec, on the lab."""
    from qdash.calibration import FilterByStatus, OneQubit, QubitTargets, TaskCall, TwoQubit
    from qdash.workflow.service import flow_targets

    open_contexts(monkeypatch)
    calls: dict[str, Any] = {}

    def spec_run(settings: Any, spec: Any, **kwargs: Any) -> Any:
        calls["spec"] = spec
        return real_run(
            settings,
            spec,
            repositories=lab.repositories(),
            options=lab.options(),
        )

    real_run = runs.run_spec_calibration_with_runtime
    monkeypatch.setattr("qdash.repository.initialize.initialize_repository", lambda: None)
    monkeypatch.setattr(runs, "resolve_launch_names", lambda name: (name, None))
    monkeypatch.setattr(runs, "load_flow_default_run_parameters", lambda *args: {})
    monkeypatch.setattr(runs, "read_source_execution_id_from_context", lambda: None)
    monkeypatch.setattr(
        runs.GitHubPolicy, "from_deployment", classmethod(lambda cls, name: cls.disabled())
    )
    monkeypatch.setattr(flow_targets, "read_target_override", lambda: None)
    monkeypatch.setattr(dask_runner, "persistent_dask_cluster", nullcontext)
    monkeypatch.setattr(runs, "run_spec_calibration_with_runtime", spec_run)
    session = CalibrationSession.open(USER, CHIP, project_id=PROJECT, backend=BACKEND)
    result = session.run(
        QubitTargets(QUBITS),
        [
            OneQubit(step_id="freq", tasks=[TaskCall(name="CheckFreq", call_id="coarse")]),
            FilterByStatus(step="freq"),
            TwoQubit(
                step_id="cr",
                target_planner="qubex-cr",
                tasks=[TaskCall(name="TimedCR", update_calibration_parameters=False)],
            ),
        ],
        name="nightly",
        note=note,
    )
    return result, calls


def test_calibration_session_runs_its_steps_as_a_spec(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, calls = _session_run(lab, monkeypatch)

    spec = calls["spec"]
    assert isinstance(spec, CalibrationSpec)
    assert [step.type for step in spec.steps] == ["OneQubit", "FilterByStatus", "TwoQubit"]
    assert result.status == "completed"
    assert (result.calibration_session_id, result.run_id) == ("session-1", "run-1")
    assert [lab.execution(eid).note["step_key"] for eid in result.execution_ids] == ["freq", "cr"]
    assert result.candidate_qids == tuple(QUBITS)
    assert set(result.steps) == {"freq", "cr"}
    cr = result.steps["cr"]
    assert isinstance(cr, TwoQubitResult)
    assert cr.successful_couplings() == ["0-1", "1-2", "2-3"]
    [kept] = result.details["filters"]
    assert isinstance(kept, FilterResult) and kept.output_qids == QUBITS


def test_each_run_of_a_flow_records_its_own_call_and_spec(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = [_session_run(lab, monkeypatch)[0] for _ in range(2)]

    notes = [[lab.execution(eid).note for eid in result.execution_ids] for result in results]
    # Each call has an ID of its own, and the second left the first one's record as it was.
    call_ids = [{note["workflow_call_id"] for note in call} for call in notes]
    assert [len(ids) for ids in call_ids] == [1, 1]
    assert call_ids[0] != call_ids[1]
    for call in notes:
        assert ["workflow_spec" in note for note in call] == [True, False]
        spec = CalibrationSpec.model_validate(call[0]["workflow_spec"])
        assert [step.type for step in spec.steps] == ["OneQubit", "FilterByStatus", "TwoQubit"]


def test_a_callers_note_never_stands_in_for_the_recorded_spec(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = {
        "workflow_spec": {"custom": "from template"},
        "workflow_call_id": "from template",
        "lab": "A",
    }

    result, _ = _session_run(lab, monkeypatch, note=note)

    first, *later = [lab.execution(eid).note for eid in result.execution_ids]
    spec = CalibrationSpec.model_validate(first["workflow_spec"])
    assert [step.type for step in spec.steps] == ["OneQubit", "FilterByStatus", "TwoQubit"]
    assert len(later) == 1
    assert not any("workflow_spec" in own for own in later)
    # Every Execution keeps the rest of the caller's note, under this call's own ID.
    assert {own["lab"] for own in (first, *later)} == {"A"}
    [call_id] = {own["workflow_call_id"] for own in (first, *later)}
    assert call_id != "from template"
    assert note["workflow_spec"] == {"custom": "from template"}


def test_a_custom_runtime_step_is_refused_before_anything_runs(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.calibration import QubitTargets
    from qdash.datamodel.task_call import TaskCall
    from qdash.workflow.service.barriers import OneQubit as RuntimeOneQubit

    open_contexts(monkeypatch)
    monkeypatch.setattr(runs, "run_spec_calibration_with_runtime", None)
    session = CalibrationSession.open(USER, CHIP, project_id=PROJECT, backend=BACKEND)

    steps: list[Any] = [
        RuntimeOneQubit(tasks=[TaskCall(name="CheckFreq")], execution_mode="parallel_batch")
    ]
    with pytest.raises(ValueError, match="have no spec to lower"):
        session.run(QubitTargets(["0"]), steps)


def _run_flow(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from unittest.mock import MagicMock

    from qdash.workflow.service.flows import calibration_run_flow

    captured: dict[str, Any] = {}
    monkeypatch.setattr(calibration_run_flow, "get_run_logger", MagicMock)
    monkeypatch.setattr(calibration_run_flow, "resolve_calib_context", MagicMock())
    monkeypatch.setattr(calibration_run_flow, "workflow_settings", lambda *a, **k: "settings")

    def spec_run(settings: Any, spec: Any, **kwargs: Any) -> SpecRunOutcome:
        captured["spec"] = (settings, spec, kwargs)
        return SpecRunOutcome(
            results=cast("Any", {"candidate_qids": ["0"]}), run_identity={}, execution_ids=()
        )

    monkeypatch.setattr(calibration_run_flow, "run_spec_calibration_with_runtime", spec_run)
    body = getattr(calibration_run_flow.calibration_run, "fn", calibration_run_flow.calibration_run)
    captured["result"] = body(
        username=USER,
        chip_id=CHIP,
        spec={
            "spec_version": 4,
            "targets": {"qids": ["0"]},
            "steps": [{"type": "OneQubit", "step_id": "t1", "tasks": [{"name": "CheckT1"}]}],
        },
    )
    return captured


def test_the_calibration_run_flow_runs_its_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    ran = _run_flow(monkeypatch)

    assert ran["result"] == {"candidate_qids": ["0"]}
    settings, spec, kwargs = ran["spec"]
    assert settings == "settings" and isinstance(spec, CalibrationSpec)
    assert [step_id(step) for step in spec.steps] == ["t1"]
    assert spec.targets == CalibrationSpecTargets(qids=["0"])
    assert kwargs == {"approved_plan": None}


# --- The production worker factory -------------------------------------------------


def worker_spec(qids: list[str] | None = None) -> WorkerSpec:
    return WorkerSpec(
        settings=settings_of().for_worker(),
        lease=WorkerLease(execution_id="20261231-001"),
        mux_mapping=MuxMappingSnapshot.of(MuxMapping.from_groups({0: qids or QUBITS})),
    )


def sent(value: Any) -> Any:
    """``value`` as a Dask worker process receives it."""
    dask_pickle = pytest.importorskip("distributed.protocol.pickle")
    return dask_pickle.loads(dask_pickle.dumps(value))


def test_a_worker_factory_pickles_and_hashes_by_its_settings() -> None:
    factory = RuntimeWorkerFactory.of(worker_spec(), ["0", "1", "0"])

    copy = sent(factory)
    assert copy == factory and hash(copy) == hash(factory)
    assert factory.qids == ("0", "1")
    assert copy.spec == worker_spec()
    assert RuntimeWorkerFactory.of(worker_spec(), ["0"]) != factory
    with pytest.raises(ValueError, match="needs the qubits of its run"):
        RuntimeWorkerFactory.of(worker_spec(), [])


def test_a_worker_factory_builds_the_registry_s_backend_unconnected(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.repository.initialize.initialize_repository", lambda: None)
    monkeypatch.setattr(
        RuntimeWorkerFactory, "task_registry", lambda self, spec: dict(PARITY_TASKS)
    )

    resources = RuntimeWorkerFactory.of(worker_spec(), ["0", "1"])()

    assert type(resources.backend) is ParityBackend
    assert resources.backend.events == []
    assert isinstance(resources.state_store, MongoCalibrationStateStore)
    provider = resources.task_result_provider
    assert isinstance(provider, HistoryTaskResultProvider) and provider.project_id == PROJECT
    assert resources.task_registry["CheckFreq"] is CheckFreq


def test_a_worker_factory_refuses_qubits_its_owner_did_not_reserve(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.common.execution_resources import ExecutionResourceScope
    from qdash.workflow.execution.settings import ReservationScope

    spec = worker_spec()
    # The owner reserved another chip: none of this run's qubits is covered.
    reserved = ExecutionResourceScope("other-chip", (), True)
    lease = spec.lease.model_copy(update={"reservation": ReservationScope.of(reserved)})
    spec = spec.model_copy(update={"lease": lease})
    monkeypatch.setattr("qdash.repository.initialize.initialize_repository", lambda: None)

    with pytest.raises(RuntimeError, match="outside the workflow's reserved resources"):
        RuntimeWorkerFactory.of(spec, ["0", "1"]).backend(spec)


def test_batches_run_in_dask_worker_processes_the_factory_set_up(
    lab: Lab, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    distributed = pytest.importorskip("distributed")
    import os

    from qdash.workflow.core import TaskCall
    from qdash.workflow.execution.dask_executor import DaskBatchExecutor
    from qdash.workflow.execution.execution_fence import execution_fence_dir
    from qdash.workflow.execution.session import ExecutionSession
    from qdash.workflow.planning import StepPlanInput, plan_from_steps

    from ..execution._dask_fakes import REGISTRY, SharedCalibrationStateStore, read_log
    from ..execution.test_session import disjoint_device, execution
    from ._spec_runner_fakes import LAB_BACKEND, LabWorkerFactory, read_history

    store_path = str(tmp_path / "store.json")
    store = SharedCalibrationStateStore(store_path)
    for qid in ("0", "1", "2", "3"):
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {FREQ: {"value": 5.0}})
    spec = worker_spec().model_copy(
        update={"settings": settings_of(backend_name=LAB_BACKEND).for_worker()}
    )
    factory = replace(
        LabWorkerFactory.of(spec, QUBITS),
        store_path=store_path,
        history_path=str(tmp_path / "history"),
        log_path=str(tmp_path / "log"),
    )
    assert sent(factory) == factory
    plan = plan_from_steps(
        [StepPlanInput("freq", tuple(QUBITS), (TaskCall("CheckFreq", call_id="coarse"),))],
        REGISTRY,
        backend=FakeBackend(),
    )
    cluster = distributed.LocalCluster(
        n_workers=2,
        threads_per_worker=1,
        processes=True,
        scheduler_kwargs={"allowed_failures": 0},
        dashboard_address=":0",
    )
    with (
        cluster,
        distributed.Client(cluster, set_as_default=False) as client,
        execution_fence_dir() as fences,
        DaskBatchExecutor(client, factory, fences) as remote,
    ):
        running = ExecutionSession(
            FakeBackend(),
            state_store=store,
            history=TaskHistoryRecorder(History(), InMemoryChipHistoryRepository(), None),
            username=USER,
            chip_id=CHIP,
            calib_dir=str(tmp_path),
            task_registry=REGISTRY,
            device=disjoint_device(),
            batch_executor=remote,
            max_workers=2,
        )
        summary = running.run(plan, execution_record=execution(), plan_digest="digest-1")

    assert summary.ok and summary.status_counts == {"succeeded": 4}
    pids = {run.worker_pid for run in summary.worker_runs}
    assert os.getpid() not in pids
    saved = read_history(str(tmp_path / "history"))
    finals = {row["qid"]: row for row in saved if row["status"] == "completed"}
    assert set(finals) == set(QUBITS)
    for row in finals.values():
        assert row["pid"] in pids
        assert row["invocation"]["step_id"] == "freq"
        assert row["invocation"]["call_id"] == "coarse"
        assert row["invocation"]["plan_digest"] == "digest-1"
    by_op = {op.site: op for op in summary.op_results}
    assert {site: op.task_id for site, op in by_op.items()} == {
        qid: row["task_id"] for qid, row in finals.items()
    }
    assert all(normalize_metric_value(op.output[FREQ]) == 5.0 for op in by_op.values())
    # The registry built each worker's backend, set up for its batches there.
    connects = [event for event in read_log(str(tmp_path / "log")) if event[2] == "connect"]
    assert connects and {event[0] for event in connects} <= pids


# --- Operator release of workers never seen to end --------------------------------


@dataclass
class LosingExecutor:
    """A batch executor that loses track of every batch's outcome while ``lose`` holds,
    and otherwise reports each target measured."""

    lose: bool = True
    worker_factory: str = "factory"
    sent: list[str] = field(default_factory=list)
    released: list[str] = field(default_factory=list)

    def fence_path(self) -> str:
        return f"/fences/batch-{len(self.sent) + len(self.released)}"

    def submit(self, request: Any) -> Any:
        self.sent.append(request.batch_id)
        return object()

    def outcome(self, request: Any, future: Any) -> Any:
        from qdash.workflow.execution.dask_executor import DaskBatchOutcome, DaskOpOutcome

        if self.lose:
            raise OSError("the scheduler connection was lost")
        ops = tuple(DaskOpOutcome(site, True, task_id=f"t-{site}") for site in request.sites)
        return DaskBatchOutcome(request.batch_id, 4242, ops=ops)

    def revoke(self, fence_path: str) -> bool:
        return True

    def release(self, fence_path: str) -> None:
        self.released.append(fence_path)


def test_a_worker_never_seen_to_end_blocks_the_session_until_an_operator_confirms_it(
    tmp_path: Path,
) -> None:
    from qdash.workflow.core import TaskCall
    from qdash.workflow.execution.session import UnconfirmedWorkerError

    from ..execution.test_session import calibration, execution, plan_of, session

    remote = LosingExecutor()
    running, _ = session(
        calibration(q0=5.0, q1=5.0), tmp_path, batch_executor=remote, max_workers=1
    )
    plan = plan_of(("freq", ["0", "1"], [TaskCall("CheckFreq", update_params=False)]))

    first = running.run(plan, execution_record=execution())

    [batch_id] = running.unconfirmed_batches()
    fence, reason = running.unconfirmed_worker_details()[batch_id]
    assert fence is not None and fence.startswith("/fences/")
    assert "OSError" in reason and running.unconfirmed_batches() == (batch_id,)
    # The rest of the run never started, and says which worker and fence held it.
    [withheld] = [why for why in first.errors.values() if why.startswith("not started")]
    assert batch_id in withheld and fence in withheld and not first.ok
    with pytest.raises(UnconfirmedWorkerError) as refused:
        running.run(plan, execution_record=execution("20261230-002"))
    message = str(refused.value)
    assert batch_id in message and fence in message and "confirm_worker_finished" in message
    assert refused.value.workers == {batch_id: (fence, reason)}
    assert len(remote.sent) == 1

    with pytest.raises(KeyError, match="no worker of batch 'typo' is held"):
        running.confirm_worker_finished("typo")
    assert running.has_unconfirmed_workers()

    running.confirm_worker_finished(batch_id)
    for resource in first.quarantined_resources:
        running.release_quarantine(resource)
    remote.lose = False
    second = running.run(plan, execution_record=execution("20261230-003"))

    assert not running.has_unconfirmed_workers() and running.unconfirmed_worker_details() == {}
    assert second.ok and second.status_counts == {"succeeded": 2}


def test_a_worker_held_without_a_fence_names_it_unknown(tmp_path: Path) -> None:
    from qdash.workflow.execution.session import UnconfirmedWorkerError

    from ..execution.test_session import calibration, session

    running, _ = session(calibration(), tmp_path)
    running.holds.hold("b1", "TimeoutError: lost")

    with pytest.raises(UnconfirmedWorkerError, match=r"batch b1 \(fence unknown: TimeoutError"):
        running.ensure_idle()
    running.confirm_worker_finished("b1", missing_ok=True)
    running.confirm_worker_finished("b1", missing_ok=True)
    running.ensure_idle()


ONE_STEP: dict[str, Any] = {
    "spec_version": 4,
    "targets": {"qids": QUBITS},
    "steps": [{"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "CheckFreq"}]}],
}


def test_a_worker_never_seen_to_end_fails_its_segment_and_keeps_the_reservation(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.workflow.execution.session import UnconfirmedWorkerError

    remote = LosingExecutor()
    lost = lab.options(in_process=False, batch_executor=remote, max_workers=1)
    runtime = lab.runtime()

    with pytest.raises(UnconfirmedWorkerError) as raised:
        run_pipeline_with(lab, runtime, ONE_STEP, lost)

    [batch_id] = raised.value.workers
    fence, reason = raised.value.workers[batch_id]
    assert fence is not None and "OSError" in reason
    # The segment's Execution failed, naming the batch, its fence, why, and what to do.
    [execution_id] = lab.execution_ids()
    failed = lab.execution(execution_id)
    assert failed.status == "failed"
    for part in (batch_id, fence, "OSError", "release the project's execution lock"):
        assert part in failed.message
    # Persisted on the Execution, so the terminal hooks of other processes keep the lock.
    assert failed.note[UNCONFIRMED_WORKERS_NOTE_KEY] == {
        batch_id: {"fence_path": fence, "reason": reason}
    }
    # The reservation stays held: a run of another flow is refused before it sends anything.
    assert lab.lock.locked and lab.lock.owner == "flow:flow-1"
    monkeypatch.setattr(run_identity, "read_flow_run_id_from_context", lambda: "flow-2")
    with pytest.raises(RuntimeError, match="Calibration is already running"):
        run_pipeline_with(lab, lab.runtime(), ONE_STEP, lost)
    assert remote.sent == [batch_id]
    # Released once an operator confirmed the worker ended, the hardware may run again.
    lab.lock.unlock(PROJECT, "flow:flow-1")
    remote.lose = False
    run_pipeline_with(lab, lab.runtime(), ONE_STEP, lost)
    assert len(remote.sent) == 5 and lab.lock.locked is False


def run_pipeline_with(
    lab: Lab, runtime: CalibrationRuntime, raw: dict[str, Any], options: SpecRunOptions
) -> Any:
    spec = CalibrationSpec.model_validate(raw)
    return run_spec_steps(runtime, spec, options=options).results


CONFIGURED: dict[str, Any] = {
    "spec_version": 4,
    "targets": {"qids": QUBITS},
    "steps": [
        {"type": "OneQubit", "step_id": "before", "tasks": [{"name": "CheckFreq"}]},
        {
            "type": "ConfigureAll",
            "call": {"name": "ConfigureAll", "run": {"configuration_mode": "ge-ef-cr"}},
        },
        {"type": "OneQubit", "step_id": "after", "tasks": [{"name": "CheckFreq"}]},
    ],
}


def test_a_configure_all_layout_switches_the_in_process_backend(lab: Lab) -> None:
    run_pipeline(lab, CONFIGURED)

    runs = [(backend, mode) for event, backend, mode in SESSIONS if event == "run"]
    old, new = id(lab.backend), {backend for backend, mode in runs if mode == "ge-ef-cr"}
    assert [mode for backend, mode in runs] == ["unset"] * 4 + ["ge-ef-cr"] * 4
    assert {backend for backend, _ in runs[:4]} == {old} and old not in new
    # The old backend's session closed before the new one opened, never both at once.
    first_new = next(i for i, entry in enumerate(SESSIONS) if entry[1] in new)
    assert ("disconnect", old, "unset") in SESSIONS[:first_new]
    assert connected_at_once(SESSIONS) == 1
    assert SESSIONS[-1][0] == "disconnect" and SESSIONS[-1][1] in new


FAILED_THEN_CONTINUED: dict[str, Any] = {
    "spec_version": 4,
    "targets": {"qids": QUBITS},
    "steps": [
        {
            "type": "OneQubit",
            "step_id": "freq",
            "tasks": [
                {"name": "CheckFreq", "call_id": "coarse"},
                {
                    "name": "RejectsThree",
                    "call_id": "fine",
                    "on_failure": "continue",
                    "update_calibration_parameters": False,
                },
                {"name": "CheckFreq", "call_id": "after", "run": {"detuning": 0.002}},
            ],
        }
    ],
}


def graph_edges(lab: Lab, execution_id: str) -> dict[tuple[str | None, str | None], int]:
    """The execution graph's edges, by the call ids of their nodes."""
    graph = build_execution_graph(execution_id, lab.history.rows(execution_id))
    calls = {node.node_id: node.call_id for node in graph.nodes}
    return {(calls[e.source], calls[e.target]): e.count for e in graph.edges}


def test_a_task_after_a_failed_call_runs_on_its_output_in_the_graph(lab: Lab) -> None:
    run = run_pipeline(lab, FAILED_THEN_CONTINUED)

    freq = run.results["steps"]["freq"].get_qubit("3")
    assert [(c["call_id"], c["status"]) for c in freq.raw["calls"]] == [
        ("coarse", "success"),
        ("fine", "failed"),
        ("after", "success"),
    ]
    [segment] = lab.execution_ids()
    assert graph_edges(lab, segment) == {("coarse", "fine"): 4, ("fine", "after"): 4}
    rows = {(r.invocation.call_id, r.qid): r for r in lab.history.rows() if r.invocation}
    assert rows["after", "3"].upstream_id == rows["fine", "3"].task_id


def test_a_task_after_a_partly_failed_fused_batch_runs_on_its_output(lab: Lab) -> None:
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {
                "type": "OneQubit",
                "step_id": "amp",
                "tasks": [
                    {"name": "CheckFreq", "call_id": "coarse"},
                    {"name": "RejectsOne", "call_id": "fused", "on_failure": "continue"},
                    {"name": "CheckFreq", "call_id": "after", "run": {"detuning": 0.002}},
                ],
            }
        ],
    }

    run_pipeline(lab, raw)

    [segment] = lab.execution_ids()
    rows = {(r.invocation.call_id, r.qid): r for r in lab.history.rows() if r.invocation}
    assert rows["fused", "1"].status == "failed"
    assert rows["after", "1"].upstream_id == rows["fused", "1"].task_id
    assert graph_edges(lab, segment) == {("coarse", "fused"): 4, ("fused", "after"): 4}


def test_dask_workers_switch_backends_and_chain_failed_tasks(lab: Lab, tmp_path: Path) -> None:
    distributed = pytest.importorskip("distributed")

    from qdash.workflow.core import TaskCall
    from qdash.workflow.execution.dask_executor import DaskBatchExecutor
    from qdash.workflow.execution.execution_fence import execution_fence_dir
    from qdash.workflow.execution.session import ExecutionSession
    from qdash.workflow.planning import StepPlanInput, plan_from_steps

    from ..execution._dask_fakes import SharedCalibrationStateStore, read_log
    from ..execution.test_session import disjoint_device, execution
    from ._spec_runner_fakes import LAB_BACKEND, LAB_TASKS, LabWorkerFactory, read_history

    store_path = str(tmp_path / "store.json")
    store = SharedCalibrationStateStore(store_path)
    for qid in QUBITS:
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {FREQ: {"value": 5.0}})
    settings = settings_of(backend_name=LAB_BACKEND).for_worker()

    def factory(mode: str | None) -> LabWorkerFactory:
        spec = worker_spec().model_copy(update={"settings": settings.with_configuration_mode(mode)})
        return replace(
            LabWorkerFactory.of(spec, QUBITS),
            store_path=store_path,
            history_path=str(tmp_path / "history"),
            log_path=str(tmp_path / "log"),
        )

    calls = (
        TaskCall("CheckFreq", call_id="coarse"),
        TaskCall("RejectsThree", call_id="fine", on_failure="continue", update_params=False),
        TaskCall("CheckFreq", call_id="after", run={"detuning": 0.002}),
    )
    plan = plan_from_steps(
        [StepPlanInput("freq", tuple(QUBITS), calls)], LAB_TASKS, backend=FakeBackend()
    )
    cluster = distributed.LocalCluster(
        n_workers=1,
        threads_per_worker=1,
        processes=True,
        scheduler_kwargs={"allowed_failures": 0},
        dashboard_address=":0",
    )
    with (
        cluster,
        distributed.Client(cluster, set_as_default=False) as client,
        execution_fence_dir() as fences,
    ):
        # Before and after a ConfigureAll that selected another layout: one worker process.
        for index, mode in enumerate((None, "ge-ef-cr")):
            with DaskBatchExecutor(client, factory(mode), fences) as remote:
                running = ExecutionSession(
                    FakeBackend(),
                    state_store=store,
                    history=TaskHistoryRecorder(History(), InMemoryChipHistoryRepository(), None),
                    username=USER,
                    chip_id=CHIP,
                    calib_dir=str(tmp_path),
                    task_registry=LAB_TASKS,
                    device=disjoint_device(),
                    batch_executor=remote,
                    max_workers=1,
                    session_reuse="safe",
                )
                summary = running.run(plan, execution_record=execution(f"20261231-00{index + 1}"))
            assert summary.status_counts == {"succeeded": 11, "failed": 1}

    sessions = [
        (event[2], event[3], event[4])
        for event in read_log(str(tmp_path / "log"))
        if event[2] in ("connect", "disconnect")
    ]
    modes = [mode for _event, _backend, mode in sessions]
    old = next(backend for _e, backend, mode in sessions if mode != "ge-ef-cr")
    switch = modes.index("ge-ef-cr")
    # The old backend's sessions (set up again after a failure spoiled one) all closed
    # before the new backend's first one opened: never two at once.
    before = sessions[:switch]
    assert {backend for _e, backend, _m in before} == {old}
    assert before[-1] == ("disconnect", old, modes[0]) and sessions[switch][0] == "connect"
    assert connected_at_once(sessions) == 1
    # The failed call's task ID chains its target's next task, in the worker's history too.
    saved = read_history(str(tmp_path / "history"))
    final = {
        (row["execution_id"], row["invocation"]["call_id"], row["qid"]): row
        for row in saved
        if row["status"] in ("completed", "failed")
    }
    for execution_id in ("20261231-001", "20261231-002"):
        fine, after = final[execution_id, "fine", "3"], final[execution_id, "after", "3"]
        assert fine["status"] == "failed" and after["upstream_id"] == fine["task_id"]


def test_a_dask_worker_whose_old_backend_failed_to_close_measures_nothing_more(
    lab: Lab, tmp_path: Path
) -> None:
    distributed = pytest.importorskip("distributed")

    from qdash.workflow.core import TaskCall
    from qdash.workflow.execution.dask_executor import DaskBatchExecutor
    from qdash.workflow.execution.execution_fence import execution_fence_dir
    from qdash.workflow.execution.session import ExecutionSession
    from qdash.workflow.planning import StepPlanInput, plan_from_steps

    from ..execution._dask_fakes import SharedCalibrationStateStore, read_log
    from ..execution.test_session import disjoint_device, execution
    from ._spec_runner_fakes import LAB_BACKEND, LAB_TASKS, LabWorkerFactory

    store_path = str(tmp_path / "store.json")
    store = SharedCalibrationStateStore(store_path)
    for qid in QUBITS:
        store.seed(CalibrationTarget(PROJECT, CHIP, qid, "qubit"), {FREQ: {"value": 5.0}})
    settings = settings_of(backend_name=LAB_BACKEND).for_worker()

    def factory(mode: str | None, *, fail_disconnect: bool) -> LabWorkerFactory:
        spec = worker_spec().model_copy(update={"settings": settings.with_configuration_mode(mode)})
        return replace(
            LabWorkerFactory.of(spec, QUBITS),
            store_path=store_path,
            history_path=str(tmp_path / "history"),
            log_path=str(tmp_path / "log"),
            fail_disconnect=fail_disconnect,
        )

    calls = (TaskCall("CheckFreq", call_id="coarse", update_params=False),)
    plan = plan_from_steps(
        [StepPlanInput("freq", tuple(QUBITS), calls)], LAB_TASKS, backend=FakeBackend()
    )
    cluster = distributed.LocalCluster(
        n_workers=1,
        threads_per_worker=1,
        processes=True,
        scheduler_kwargs={"allowed_failures": 0},
        dashboard_address=":0",
    )
    summaries = []
    with (
        cluster,
        distributed.Client(cluster, set_as_default=False) as client,
        execution_fence_dir() as fences,
    ):
        # The old layout's backend fails to close when the new layout's batches arrive.
        old_layout = factory(None, fail_disconnect=True)
        for index, chosen in enumerate((old_layout, factory("ge-ef-cr", fail_disconnect=False))):
            with DaskBatchExecutor(client, chosen, fences) as remote:
                running = ExecutionSession(
                    FakeBackend(),
                    state_store=store,
                    history=TaskHistoryRecorder(History(), InMemoryChipHistoryRepository(), None),
                    username=USER,
                    chip_id=CHIP,
                    calib_dir=str(tmp_path),
                    task_registry=LAB_TASKS,
                    device=disjoint_device(),
                    batch_executor=remote,
                    max_workers=1,
                    session_reuse="safe",
                )
                summaries.append(
                    running.run(plan, execution_record=execution(f"20261231-01{index}"))
                )

    first, second = summaries
    assert first.ok and second.status_counts == {"failed": 4}
    assert all("UnclosedSessionError" in why for why in second.errors.values())
    log = read_log(str(tmp_path / "log"))
    # The new layout's backend never opened, and nothing measured after the old one's
    # close failed: every later batch was refused before the hardware.
    assert [event[4] for event in log if event[2] == "connect"] == ["qubit"]
    failed_close = next(i for i, event in enumerate(log) if event[2] == "disconnect")
    assert not [event for event in log[failed_close:] if event[2] in ("connect", "run")]
    # Each refused batch first tried to close the old backend again (and the process may
    # try once more as it exits).
    closes = [event for event in log if event[2] == "disconnect"]
    assert len(closes) >= 4 and {(event[3], event[4]) for event in closes} == {(log[0][3], "qubit")}


def assert_reservation_kept(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, runtime: CalibrationRuntime, reason: str
) -> dict[str, Any]:
    """The interrupted run's segment failed with its held worker noted on it, and its
    reservation blocks a run of another flow; the note, as persisted."""
    [execution_id] = lab.execution_ids()
    failed = lab.execution(execution_id)
    assert failed.status == "failed"
    [(batch_id, held)] = failed.note[UNCONFIRMED_WORKERS_NOTE_KEY].items()
    assert held["fence_path"] and held["reason"] == reason, batch_id
    assert lab.lock.locked and lab.lock.owner == "flow:flow-1"
    monkeypatch.setattr(run_identity, "read_flow_run_id_from_context", lambda: "flow-2")
    with pytest.raises(RuntimeError, match="Calibration is already running"):
        run_pipeline_with(lab, lab.runtime(), ONE_STEP, lab.options())
    return failed.note


def test_an_interrupt_after_a_worker_was_lost_keeps_its_note_and_reservation(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.workflow.execution.session import ExecutionSession

    measured = ExecutionSession.run

    def interrupted(self: Any, *args: Any, **kwargs: Any) -> Any:
        measured(self, *args, **kwargs)
        # SIGINT after the lost worker was held, before the segment completed.
        raise KeyboardInterrupt

    monkeypatch.setattr(ExecutionSession, "run", interrupted)
    runtime = lab.runtime()
    options = lab.options(in_process=False, batch_executor=LosingExecutor(), max_workers=1)

    with pytest.raises(KeyboardInterrupt):
        run_pipeline_with(lab, runtime, ONE_STEP, options)

    assert_reservation_kept(lab, monkeypatch, runtime, "OSError: the scheduler connection was lost")


@dataclass
class StallingExecutor(LosingExecutor):
    """A batch executor whose batch is still measuring in its worker when the run is
    interrupted (SIGINT once it was sent); its outcome comes back only once ``answer`` is
    set, then lost."""

    answer: threading.Event = field(default_factory=threading.Event)

    @override
    def outcome(self, request: Any, future: Any) -> Any:
        # SIGINT once the driver waits on this batch, as an operator's Ctrl-C arrives.
        threading.Timer(0.2, os.kill, args=(os.getpid(), signal.SIGINT)).start()
        self.answer.wait(timeout=20.0)
        raise OSError("the scheduler connection was lost")

    @override
    def revoke(self, fence_path: str) -> bool:
        return False  # It started: it cannot be kept from running.


def test_an_interrupt_while_a_worker_measures_keeps_its_note_and_reservation(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.workflow.execution.session import INTERRUPTED_WORKER_REASON

    remote = StallingExecutor()
    runtime = lab.runtime()
    options = lab.options(in_process=False, batch_executor=remote, max_workers=1)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_pipeline_with(lab, runtime, ONE_STEP, options)

        assert_reservation_kept(lab, monkeypatch, runtime, INTERRUPTED_WORKER_REASON)
    finally:
        remote.answer.set()
    # The outcome lost later changes nothing: the reservation stays until an operator.
    time.sleep(0.1)
    assert lab.lock.locked and lab.lock.owner == "flow:flow-1"


LOST = "OSError: the scheduler connection was lost"


def test_an_interruption_never_replaces_or_lifts_a_lost_worker_s_hold(tmp_path: Path) -> None:
    from ..execution.test_session import calibration, session

    running, _ = session(calibration(), tmp_path)
    running.holds.hold("b1", LOST, "/fences/b1")

    running.holds.hold_interrupted("b1", "/fences/other")
    running.holds.seen_to_end("b1")

    assert running.unconfirmed_worker_details() == {"b1": ("/fences/b1", LOST)}
    # Only an interruption hold is lifted by its worker's outcome.
    running.holds.hold_interrupted("b2", "/fences/b2")
    running.holds.seen_to_end("b2")
    assert running.unconfirmed_batches() == ("b1",)


@dataclass
class SlowlyLosingExecutor(LosingExecutor):
    """Loses each started batch's outcome once the driver waits on it."""

    @override
    def outcome(self, request: Any, future: Any) -> Any:
        time.sleep(0.2)
        return super().outcome(request, future)

    @override
    def revoke(self, fence_path: str) -> bool:
        return False  # It started: it cannot be kept from running.


def interrupt_right_after_the_loss(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """SIGINT the run right after a lost outcome is held, before the batch's own future
    completes (it completes once the returned event is set)."""
    from qdash.workflow.execution.freshness import WorkerHolds

    hold = WorkerHolds.hold
    complete = threading.Event()

    def held_then_interrupted(self: Any, batch_id: str, reason: str, *args: Any) -> None:
        hold(self, batch_id, reason, *args)
        if reason.startswith("OSError"):
            os.kill(os.getpid(), signal.SIGINT)
            complete.wait(timeout=20.0)

    monkeypatch.setattr(WorkerHolds, "hold", held_then_interrupted)
    return complete


def test_an_interrupt_racing_a_lost_outcome_keeps_the_loss_in_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.workflow.core import TaskCall
    from qdash.workflow.execution.session import UnconfirmedWorkerError

    from ..execution.test_session import calibration, eventually, execution, plan_of, session

    complete = interrupt_right_after_the_loss(monkeypatch)
    running, _ = session(
        calibration(q0=5.0), tmp_path, batch_executor=SlowlyLosingExecutor(), max_workers=1
    )
    plan = plan_of(("freq", ["0"], [TaskCall("CheckFreq", update_params=False)]))
    try:
        with pytest.raises(KeyboardInterrupt):
            running.run(plan, execution_record=execution())
        [batch_id] = running.unconfirmed_batches()
        fence, reason = running.unconfirmed_worker_details()[batch_id]
        assert reason == LOST and fence is not None
    finally:
        complete.set()
    # The batch's future completes and settles: its loss stays held, with its fence.
    eventually(lambda: not running._unfinished)
    assert running.unconfirmed_worker_details() == {batch_id: (fence, LOST)}
    with pytest.raises(UnconfirmedWorkerError, match="OSError"):
        running.ensure_idle()


def test_an_interrupt_racing_a_lost_outcome_keeps_its_note_and_reservation(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    complete = interrupt_right_after_the_loss(monkeypatch)
    runtime = lab.runtime()
    options = lab.options(in_process=False, batch_executor=SlowlyLosingExecutor(), max_workers=1)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_pipeline_with(lab, runtime, ONE_STEP, options)
    finally:
        complete.set()
    time.sleep(0.1)

    note = assert_reservation_kept(lab, monkeypatch, runtime, LOST)
    assert lab.lock.locked and lab.lock.owner == "flow:flow-1"
    assert next(iter(note[UNCONFIRMED_WORKERS_NOTE_KEY].values()))["fence_path"]


READ_THEN_OVERWRITTEN: dict[str, Any] = {
    "spec_version": 4,
    "targets": {"qids": QUBITS},
    "steps": [
        {"type": "OneQubit", "step_id": "amp", "tasks": [{"name": "AmpRejectsThree"}]},
        {
            "type": "OneQubit",
            "step_id": "fine",
            "tasks": [{"name": "CheckFreq", "run": {"detuning": 0.06}}],
        },
    ],
}


def test_a_failed_read_never_skips_the_next_step_s_overwrite_as_in_v1(lab: Lab) -> None:
    """Step 1 reads the frequency and fails on qubit 3; step 2 overwrites the frequency.
    Only the order between them matters: step 2 runs on every qubit, as V1 runs it."""
    before = {qid: revision_of(lab, qid) for qid in QUBITS}

    run = run_pipeline(lab, READ_THEN_OVERWRITTEN)

    amp, fine = run.results["steps"]["amp"], run.results["steps"]["fine"]
    assert amp.failed_qids() == ["3"] and fine.successful_qids() == QUBITS
    # Every op ran, as in V1: four amplitude checks (one failed) and four frequency checks.
    ran = [row for row in lab.history.rows() if row.status in ("completed", "failed")]
    assert sorted((row.name, row.qid, row.status) for row in ran) == sorted(
        [("AmpRejectsThree", qid, "failed" if qid == "3" else "completed") for qid in QUBITS]
        + [("CheckFreq", qid, "completed") for qid in QUBITS]
    )
    # Each frequency was rewritten once, qubit 3's included, as a serial V1 run leaves it.
    for qid in QUBITS:
        value = lab.store.read_parameters(CalibrationTarget(PROJECT, CHIP, qid, "qubit"))
        assert value is not None
        assert value[FREQ]["value"] == pytest.approx(RISING[qid] + 0.06)
        assert revision_of(lab, qid) == before[qid] + 1


def revision_of(lab: Lab, qid: str) -> int:
    found = lab.store.read_parameters_with_revisions(CalibrationTarget(PROJECT, CHIP, qid, "qubit"))
    assert found is not None
    return found[1][FREQ]


@pytest.mark.parametrize(
    ("capability", "expected"),
    [
        # The run's MUXes hold qubits 0-1 and 2-3; calls of two hold one MUX each.
        (BatchCapability(max_one_qubit_batch=2), [("0", "1"), ("2", "3")]),
        (BatchCapability(max_one_qubit_batch=4), [("0", "1", "2", "3")]),
        # A backend without a batch capability measures every qubit alone.
        (None, []),
    ],
    ids=["two", "four", "none"],
)
def test_a_batch_step_shares_calls_as_large_as_the_backend_allows(
    lab: Lab,
    monkeypatch: pytest.MonkeyPatch,
    capability: BatchCapability | None,
    expected: list[tuple[str, ...]],
) -> None:
    # The given capability replaces the fake's own; None leaves the backend without one.
    kept = tuple(c for c in lab.backend.capabilities if not isinstance(c, BatchCapability))
    capabilities = (*kept, *((capability,) if capability else ()))
    monkeypatch.setattr(lab.backend, "capabilities", capabilities)
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {
                "type": "OneQubit",
                "step_id": "amp",
                "batch": True,
                "tasks": [{"name": "CheckAmplitude"}],
            }
        ],
    }

    run = run_pipeline(lab, raw)

    assert run.results["steps"]["amp"].successful_qids() == QUBITS
    fused = [event[2] for event in lab.backend.events if event[0] == "batch"]
    assert sorted(fused) == expected


SKIPPED_READ_THEN_OVERWRITTEN: dict[str, Any] = {
    "spec_version": 4,
    "targets": {"qids": QUBITS},
    "steps": [
        {
            "type": "OneQubit",
            "step_id": "amp",
            "tasks": [
                {"name": "TriggerFailsThree", "call_id": "trigger"},
                {"name": "CheckAmplitude", "call_id": "amp"},
            ],
        },
        {
            "type": "OneQubit",
            "step_id": "fine",
            "tasks": [{"name": "CheckFreq", "call_id": "fine", "run": {"detuning": 0.06}}],
        },
        {
            "type": "OneQubit",
            "step_id": "after",
            "tasks": [{"name": "CheckFreq", "call_id": "after", "run": {"detuning": 0.002}}],
        },
    ],
}


def test_a_skipped_read_never_skips_or_fakes_the_next_step_s_overwrite_as_in_v1(
    lab: Lab,
) -> None:
    """Step 1's ``trigger`` fails on qubit 3, so its ``amp`` (it reads the frequency) is
    skipped there. Step 2 overwrites the frequency: it only had to wait for ``amp``, so it
    really runs on qubit 3 (never counted done unrun), and step 3 reads what it wrote."""
    before = {qid: revision_of(lab, qid) for qid in QUBITS}

    run = run_pipeline(lab, SKIPPED_READ_THEN_OVERWRITTEN)

    amp = run.results["steps"]["amp"].get_qubit("3")
    assert [(c["call_id"], c["status"]) for c in amp.raw["calls"]] == [
        ("trigger", "failed"),
        ("amp", "skipped"),
    ]
    for key in ("fine", "after"):
        assert run.results["steps"][key].successful_qids() == QUBITS
    # What V1 records: 4 triggers (one failed), 3 amps, then 4 fines and 4 afters, each
    # really run: on the hardware, with a task result and a published value.
    ran = [row for row in lab.history.rows() if row.status in ("completed", "failed")]
    assert len(ran) == 15
    calls = {(row.invocation.call_id, row.qid): row for row in ran if row.invocation}
    measured = [e[2] for e in lab.backend.events if e[:2] == ("run", "CheckFreq")]
    assert sorted(measured) == sorted(QUBITS * 2)
    for qid in QUBITS:
        assert ("fine", qid) in calls and ("after", qid) in calls
        value = lab.store.read_parameters(CalibrationTarget(PROJECT, CHIP, qid, "qubit"))
        assert value is not None
        assert value[FREQ]["value"] == pytest.approx(RISING[qid] + 0.06 + 0.002)
        assert revision_of(lab, qid) == before[qid] + 2
        # ``after`` read what ``fine`` wrote, and the graph links them.
        assert calls["after", qid].upstream_id == calls["fine", qid].task_id
    fine3 = run.results["steps"]["fine"].get_qubit("3")
    assert fine3 is not None and fine3.call_metric("fine", FREQ) == pytest.approx(5.36)
    [segment] = lab.execution_ids()
    edges = graph_edges(lab, segment)
    assert edges[("fine", "after")] == 4
    assert edges[("amp", "fine")] == 3 and edges[("trigger", "fine")] == 1


def test_failed_spec_graph_build_does_not_leak_run_active_or_suppress_lock_release(
    lab: Lab,
) -> None:
    """When ``spec.logical_graph()`` raises during ``_SpecRun`` construction, ``reservation.run_active``
    must remain ``False`` so hardware reservation release is never suppressed."""
    from qdash.common.execution_resources import ExecutionResourceScope
    from qdash.datamodel.calibration_spec import OneQubitStep

    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"qids": QUBITS},
            "steps": [
                {"type": "OneQubit", "step_id": "first", "tasks": [{"name": "CheckFreq"}]},
                {"type": "OneQubit", "step_id": "second", "tasks": [{"name": "CheckFreq"}]},
            ],
        }
    )
    # Mutate spec to introduce duplicate step_id so _SpecRun fails.
    second = spec.steps[1]
    assert isinstance(second, OneQubitStep)
    second.step_id = "first"
    runtime = lab.runtime()
    # Acquire a lock beforehand to verify release_lock_if_acquired is not suppressed afterward.
    runtime.acquire_resource_scope(
        ExecutionResourceScope(chip_id=CHIP, resources=("qubit:0",), exclusive=False)
    )
    assert lab.lock.locked is True

    with pytest.raises(ValueError, match="reuses step_id 'first'"):
        run_spec_steps(runtime, spec, options=lab.options())

    assert runtime.reservation.run_active is False
    runtime.release_lock_if_acquired()
    assert lab.lock.locked is False


def test_a_spec_with_duplicate_step_ids_is_refused_before_approval_or_lock(lab: Lab) -> None:
    """A spec changed after its validation so that two steps share a ``step_id`` fails before
    the approval callback runs or any hardware lock is acquired."""
    from qdash.datamodel.calibration_spec import OneQubitStep

    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"qids": QUBITS},
            "steps": [
                {"type": "OneQubit", "step_id": "first", "tasks": [{"name": "CheckFreq"}]},
                {"type": "OneQubit", "step_id": "second", "tasks": [{"name": "CheckFreq"}]},
            ],
        }
    )
    second = spec.steps[1]
    assert isinstance(second, OneQubitStep)
    second.step_id = "first"
    approvals: list[dict[str, Any]] = []
    runtime = lab.runtime()

    with pytest.raises(ValueError, match="reuses step_id 'first'"):
        run_spec_steps(
            runtime,
            spec,
            approved_plan=cast("Any", lambda **kwargs: approvals.append(kwargs)),
            options=lab.options(),
        )

    assert approvals == []
    assert lab.lock.try_lock_calls == []
    assert lab.lock.locked is False
    assert runtime.reservation.run_active is False


def test_only_a_barrier_gets_a_runtime_step_and_only_when_it_runs(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[tuple[str, int]] = []
    runtime = lab.runtime()

    def build(step: Any) -> Any:
        built.append((step.type, len(lab.execution_ids())))
        return build_barrier_step(step)

    monkeypatch.setattr(spec_runner, "build_barrier_step", build)

    run_pipeline(lab, runtime=runtime)

    # Each with the Executions opened before it: none of the calibration segments' steps.
    assert built == [("ConfigureAll", 0)]


# --- Filters and Barrier steps --------------------------------------------------------------


class ResonatorEstimate(FakeTask):
    """A resonator spectroscopy that finds an estimate, and no readout frequency proper."""

    name = "CheckResonatorSpectroscopy"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "estimated_resonator_frequency": OutputParameterSpec()
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=7.0)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"estimated_resonator_frequency": run_result.raw_result})


class ChevronMissesOne(FakeTask):
    """A chevron that succeeds everywhere, but whose ``fine`` scan finds nothing on qubit 1."""

    name = "CheckAdaptiveChevron"
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "fine": RunParameterSpec(value_type="bool", default=False)
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {FREQ: OutputParameterSpec()}

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None if qid == "1" and self.run_bool("fine") else 6.0)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        found = run_result.raw_result
        return self.accept(outputs={} if found is None else {FREQ: found})


def measured_by_bring_up(call_id: str, qid: str) -> dict[str, Any]:
    """What the two tasks above report, by call."""
    if call_id == ResonatorEstimate.name:
        return {"estimated_resonator_frequency": 7.0}
    return {} if (call_id, qid) == ("fine", "1") else {FREQ: 6.0}


def amplitude(step_id: str, **fields: Any) -> dict[str, Any]:
    call = {"name": "CheckAmplitude"}
    return {"type": "OneQubit", "step_id": step_id, "tasks": [call], **fields}


def mux_spec(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"spec_version": 4, "targets": {"mux_ids": [0, 1]}, "steps": list(steps)}


MUX_BRING_UP: dict[str, Any] = {
    "type": "BringUp",
    "step_id": "bringup",
    "tasks": [
        {"name": "CheckFreq", "call_id": "resonator"},
        {"name": "CheckFreq", "call_id": "qubit"},
    ],
}


def hardware_bring_up(
    monkeypatch: pytest.MonkeyPatch,
    *,
    step: dict[str, Any] = MUX_BRING_UP,
    failed: Collection[str] = (),
    outputs: Callable[[str, str], dict[str, Any]] = lambda _call, _qid: {},
) -> dict[str, Any]:
    """``step`` in a hardware mode, which the run hands to ``BringUp.execute``: a fake here.
    Its call ``resonator`` is MUX-level, measured on qubits 0 and 2 alone; ``qubit`` fails on
    ``failed``, and every other call succeeds."""
    from qdash.workflow.execution.call_results import NOT_MUX_REPRESENTATIVE
    from qdash.workflow.service.barriers import BringUp
    from qdash.workflow.service.barriers.bringup import bringup_metrics
    from qdash.workflow.service.results import build_one_qubit_result

    def call(name: str, call_id: str, qid: str) -> dict[str, Any]:
        made = {"call_id": call_id, "name": name}
        if call_id == "resonator" and qid not in "02":
            return {**made, "status": "skipped", "reason": NOT_MUX_REPRESENTATIVE}
        if call_id == "qubit" and qid in failed:
            return {**made, "status": "failed", "error": "no signal"}
        return {**made, "status": "success", "output": outputs(call_id, qid)}

    def execute(self: BringUp, _session: Any, _targets: Any, ctx: StepContext) -> StepContext:
        raw = {
            qid: {
                "status": "success",
                "calls": [call(t["name"], t.get("call_id", t["name"]), qid) for t in step["tasks"]],
            }
            for qid in QUBITS
        }
        ctx.record_step_result(
            "bringup", build_one_qubit_result({"fake": raw}, "bringup", bringup_metrics)
        )
        return ctx

    monkeypatch.setattr(BringUp, "execute", execute)
    # The lab's tasks are not registered for a hardware mode, and nothing here runs in one.
    monkeypatch.setattr(BringUp, "preflight", lambda *args, **kwargs: None)
    monkeypatch.setattr(BringUp, "preflight_targets", lambda *args, **kwargs: None)
    return {**step, "execution_mode": "parallel_batch"}


@pytest.mark.parametrize(
    ("calls", "kept"),
    [
        ([None], ["0", "1", "2"]),
        (["resonator"], ["0", "2"]),
        ([None, "resonator"], ["0", "2"]),
    ],
    ids=["step", "call", "both"],
)
def test_a_filter_reads_each_call_of_a_step_run_on_its_own_runtime(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, calls: list[str | None], kept: list[str]
) -> None:
    """A hardware-mode BringUp measures its MUX-level call on qubits 0 and 2 only: the other
    members did not fail the step, and the call alone has no result on them."""
    bring_up = hardware_bring_up(monkeypatch, failed={"3"})
    filters = [{"type": "FilterByStatus", "step": "bringup", "call_id": call} for call in calls]

    results = run_pipeline(lab, mux_spec(bring_up, *filters, amplitude("after"))).results

    assert results["candidate_qids"] == kept
    assert results["steps"]["after"].all_qids() == kept


@pytest.mark.parametrize("barrier", [(), ({"type": "Barrier"},)], ids=["filter", "barrier"])
def test_a_later_filter_changes_nothing_an_earlier_one_decided(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, barrier: tuple[dict[str, Any], ...]
) -> None:
    """The first filter reads the whole step, the last one its MUX-level call alone, which has
    a result on qubits 0 and 2 only."""
    raw = mux_spec(
        hardware_bring_up(monkeypatch),
        {"type": "FilterByStatus", "step": "bringup"},
        amplitude("between"),
        *barrier,
        {"type": "FilterByStatus", "step": "bringup", "call_id": "resonator"},
        amplitude("after"),
    )

    results = run_pipeline(lab, raw).results

    first, last = results["filters"]
    assert (first.output_qids, last.input_qids) == (QUBITS, QUBITS)
    assert results["steps"]["between"].successful_qids() == QUBITS
    assert last.output_qids == ["0", "2"]
    assert results["steps"]["after"].all_qids() == ["0", "2"]


STATUS, WAIT = {"type": "FilterByStatus"}, {"type": "Barrier"}


@pytest.mark.parametrize(
    "between",
    [(STATUS,), (WAIT, STATUS), (STATUS, WAIT)],
    ids=["filter", "barrier-filter", "filter-barrier"],
)
def test_a_step_never_fails_on_a_qubit_the_filter_before_it_left_out(
    lab: Lab, between: tuple[dict[str, Any], ...]
) -> None:
    """``amp`` reads the frequency ``freq`` failed to publish on qubit 3."""
    freq = {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "RejectsThree"}]}
    raw = {**mux_spec(freq, *between, amplitude("amp")), "targets": {"qids": QUBITS}}

    results = run_pipeline(lab, raw).results

    steps = results["steps"]
    assert (steps["freq"].failed_qids(), steps["amp"].failed_qids()) == (["3"], [])
    assert steps["amp"].all_qids() == results["candidate_qids"] == ["0", "1", "2"]
    [execution_id] = lab.execution_ids()
    assert lab.execution(execution_id).note[NOTE_RUNTIME_KEY]["excluded_ops"] == 1


@pytest.mark.parametrize("update", [True, False], ids=["publishes", "measures-only"])
@pytest.mark.parametrize("hardware", [False, True], ids=["scheduled", "hardware-mode"])
def test_a_step_metric_is_the_one_value_its_result_and_its_filter_read(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, hardware: bool, update: bool
) -> None:
    """The last call of a metric's task decides: qubit 1's last chevron finds no frequency,
    though its first one did. A resonator estimate stands in for a readout frequency."""
    for task in (ResonatorEstimate, ChevronMissesOne):
        monkeypatch.setitem(PARITY_TASKS, task.name, task)
    chevron = {"name": ChevronMissesOne.name, "update_calibration_parameters": update}
    calls = [
        {"name": ResonatorEstimate.name, "update_calibration_parameters": update},
        {**chevron, "call_id": "rough"},
        {**chevron, "call_id": "fine", "run": {"fine": True}},
    ]
    step: dict[str, Any] = {"type": "BringUp", "step_id": "bringup", "tasks": calls}
    if hardware:
        step = hardware_bring_up(monkeypatch, step=step, outputs=measured_by_bring_up)

    def above(metric: str, threshold: float) -> dict[str, Any]:
        source = {"step": "bringup", "metric": metric, "threshold": threshold}
        return {"type": "FilterByMetric", **source}

    raw = mux_spec(step, above("readout_frequency", 6.5), above(FREQ, 5.0), amplitude("after"))
    raw["targets"] = {"qids": QUBITS}

    results = run_pipeline(lab, raw).results

    by_qid = {qid: data.metrics for qid, data in results["steps"]["bringup"].qubits.items()}
    readout = {"readout_frequency": 7.0}
    assert by_qid == {q: readout if q == "1" else {**readout, FREQ: 6.0} for q in QUBITS}
    readout_filter, frequency_filter = results["filters"]
    assert readout_filter.output_qids == QUBITS
    assert frequency_filter.output_qids == ["0", "2", "3"]
    assert frequency_filter.excluded_reasons == {"1": f"missing metric {FREQ}"}
    assert results["steps"]["after"].all_qids() == ["0", "2", "3"]


def test_a_cr_schedule_after_a_filter_sees_only_the_qubits_it_kept(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.plugin_sdk import TargetPlan
    from qdash.workflow.planning import pair_planning

    offered: list[list[str]] = []

    def plan_pairs(**kwargs: Any) -> TargetPlan:
        offered.append(sorted(kwargs["candidates"]))
        return TargetPlan(selected_targets=("1-2",))

    monkeypatch.setattr(pair_planning, "plan_pairs", plan_pairs)
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "RejectsThree"}]},
            {"type": "FilterByStatus", "step": "freq"},
            {"type": "GenerateCRSchedule"},
            {"type": "TwoQubit", "step_id": "cr", "tasks": [CR_CALL]},
        ],
    }

    results = run_pipeline(lab, raw).results

    assert offered == [["0", "1", "2"]]
    assert results["steps"]["cr"].successful_couplings() == ["1-2"]


def test_barriers_alone_take_no_execution_and_keep_every_candidate(lab: Lab) -> None:
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [{"type": "Barrier"}, {"type": "Barrier"}],
    }

    results = run_pipeline(lab, raw).results

    assert results["candidate_qids"] == QUBITS and "steps" not in results
    assert lab.execution_ids() == [] and lab.lock.locked is False


def test_a_filter_with_nothing_after_it_to_measure_has_an_execution_of_its_own(lab: Lab) -> None:
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [
            {"type": "OneQubit", "step_id": "freq", "tasks": [{"name": "RejectsThree"}]},
            {"type": "ConfigureAll"},
            {"type": "Barrier"},
            {"type": "FilterByStatus", "step": "freq"},
        ],
    }

    run = run_pipeline(lab, raw)

    assert run.results["candidate_qids"] == ["0", "1", "2"]
    *_, decided = [lab.execution(eid) for eid in lab.execution_ids()]
    assert (decided.status, decided.note["step_kind"]) == ("completed", "filter")
    assert decided.note[NOTE_FILTER_RESULTS]["filter_by_status"]["eligible_qids"] == [
        "0",
        "1",
        "2",
    ]
    # It reserved no hardware session: nothing was measured.
    assert (decided.execution_id, True) not in lab.connections


ECHO_STEPS = [
    {"type": "OneQubit", "step_id": step_id, "tasks": [{"name": task}]}
    for step_id, task in (("pulse", "CheckAmplitude"), ("refine", "RefineFreq"), ("echo", "Echo"))
]
"""``echo`` needs the pulse, which an unreadable one may replace during ``refine``."""
ECHOED = {"type": "FilterByStatus", "step": "echo"}
PLANNED_CR = {"type": "TwoQubit", "step_id": "cr", "target_planner": "qubex-cr", "tasks": [CR_CALL]}


def echo_spec(*after: dict[str, Any]) -> dict[str, Any]:
    return {"spec_version": 4, "targets": {"qids": QUBITS}, "steps": [*ECHO_STEPS, *after]}


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the lifecycle does once an Execution completed, in order."""
    done: list[str] = []
    for name in ("publish_chip_history", "push_to_github_if_configured"):
        monkeypatch.setattr(f"{LIFECYCLE}.{name}", lambda *_a, _name=name, **_k: done.append(_name))
    return done


def test_a_segment_that_leaves_an_op_unrun_fails_its_execution_and_the_run(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, published: list[str]
) -> None:
    monkeypatch.setattr(RefineFreq, "QUBITS", {"1"})
    monkeypatch.setattr(RefineFreq, "MEANWHILE", lab.spoil_amplitude, raising=False)
    messages: list[str] = []
    logger = SimpleNamespace(
        **{level: lambda m, *a: messages.append(m % a) for level in ("info", "warning", "error")}
    )
    monkeypatch.setattr(spec_runner, "get_run_logger", lambda: logger)

    with pytest.raises(RuntimeError, match="segment-1 did not finish") as stopped:
        run_pipeline(lab, echo_spec({"type": "ConfigureAll"}, amplitude("after")))

    held = "input parameter invalidated: amplitude@1 (by unreadable database value)"
    assert f"1 unfinished: echo:Echo@1 ({held}" in str(stopped.value)
    # Neither the hardware step nor the segment after it was reached.
    [execution_id] = lab.execution_ids()
    execution = lab.execution(execution_id)
    assert execution.status == "failed" and lab.configured == []
    assert execution.note[NOTE_RUNTIME_KEY]["unfinished_ops"] == ["echo:Echo@1"]
    assert published == [] and lab.lock.locked is False
    assert not any("completed successfully" in message for message in messages)


def test_an_undecided_qubit_is_recorded_apart_and_stops_the_run(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, published: list[str]
) -> None:
    """Qubits 0 and 3 echo, 2 fails to, and 1 never could: no pair is planned on that."""
    monkeypatch.setattr(RefineFreq, "QUBITS", {"1"})
    monkeypatch.setattr(RefineFreq, "MEANWHILE", lab.spoil_amplitude, raising=False)
    monkeypatch.setattr(Echo, "FAILS", {"2"})
    contexts: list[StepContext] = []
    made = spec_runner.StepContext
    monkeypatch.setattr(spec_runner, "StepContext", lambda: contexts.append(made()) or contexts[-1])

    with pytest.raises(
        RuntimeError, match=r"filter 'filter_by_status_4' left qubits \['1'\] undecided"
    ):
        run_pipeline(
            lab, echo_spec(ECHOED, {"type": "FilterByStatus", "step": "pulse"}, PLANNED_CR)
        )

    [ctx] = contexts
    first, second = ctx.filters
    assert (first.output_qids, first.pending_qids) == (["0", "3"], ["1"])
    assert set(first.excluded_reasons) == {"2"} and first.filtered_out == ["2"]
    assert (second.input_qids, second.pending_qids) == (["0", "3"], [])
    # Left out on purpose: qubit 2 alone.
    assert ctx.candidate_qids == ["0", "1", "3"]
    [execution_id] = lab.execution_ids()
    execution = lab.execution(execution_id)
    assert execution.status == "failed" and published == []
    assert execution.note[NOTE_FILTER_RESULTS]["filter_by_status_4"]["pending_qids"] == ["1"]


def test_a_run_whose_ops_all_ended_completes_whatever_failed(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, published: list[str]
) -> None:
    monkeypatch.setattr(RefineFreq, "QUBITS", set[str]())
    monkeypatch.setattr(Echo, "FAILS", set(QUBITS))

    results = run_pipeline(lab, echo_spec(ECHOED, amplitude("after"), PLANNED_CR)).results

    assert results["candidate_qids"] == [] and results["filters"][0].filtered_out == QUBITS
    statuses = [lab.execution(eid).status for eid in lab.execution_ids()]
    assert statuses == ["completed"] * len(statuses)
    assert published.count("publish_chip_history") == len(statuses)


MUX_SCAN: dict[str, Any] = {
    "type": "BringUp",
    "step_id": "bringup",
    "tasks": [
        {"name": "MuxScan", "call_id": "resonator"},
        {"name": "ReadsReadout", "call_id": "qubit"},
    ],
}


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for task in (MuxScan, ReadsReadout):
        monkeypatch.setitem(PARITY_TASKS, task.name, task)
    yield
    MuxScan.REJECTS = set()


@pytest.mark.usefixtures("scans")
@pytest.mark.parametrize("mode", [None, "auto"])
def test_a_scheduled_bring_up_shares_the_run_and_reports_as_a_hardware_one(
    lab: Lab, mode: str | None
) -> None:
    bring_up = {**MUX_SCAN, **({"execution_mode": mode} if mode is not None else {})}

    run = run_pipeline(lab, mux_spec(bring_up, amplitude("after")))

    [execution_id] = lab.execution_ids()
    measured = [e[2] for e in lab.backend.events if e[:2] == ("run", "MuxScan")]
    assert sorted(measured) == ["0", "2"]
    result = run.results["steps"]["bringup"]
    assert run.results["metadata"]["bringup"] is result
    assert result.successful_qids() == QUBITS
    by_qid = {qid: call_results(data.raw) for qid, data in result.qubits.items()}
    assert {qid: calls[0].get("reason") for qid, calls in by_qid.items()} == {
        "0": None, "1": NOT_MUX_REPRESENTATIVE, "2": None, "3": NOT_MUX_REPRESENTATIVE,
    }  # fmt: skip
    assert {calls[1]["status"] for calls in by_qid.values()} == {"success"}
    assert processed_qids(result) == ["0", "2"]
    rows = {(row.name, row.qid): row for row in lab.history.rows(execution_id)}
    for qid in QUBITS:
        # Each qubit's chain goes through its own share of the scan.
        scan, after = rows["MuxScan", qid], rows["ReadsReadout", qid]
        assert after.upstream_id == scan.task_id


@pytest.mark.usefixtures("scans")
@pytest.mark.parametrize("call", [None, "resonator"], ids=["step", "call"])
@pytest.mark.parametrize(
    "between", [(), ({"type": "Barrier"},), ({"type": "ConfigureAll"},)],
    ids=["same", "barrier", "later-segment"],
)  # fmt: skip
def test_a_status_filter_reads_what_a_shared_scan_found_on_each_qubit(
    lab: Lab, between: tuple[dict[str, Any], ...], call: str | None
) -> None:
    """The fit of qubit 3 fails; the scan found qubit 1 as well, from its representative's call."""
    MuxScan.REJECTS = {"3"}
    status = {"type": "FilterByStatus", "step": "bringup", "call_id": call}

    results = run_pipeline(lab, mux_spec(MUX_SCAN, *between, status, amplitude("after"))).results

    kept = ["0", "1", "2"]
    assert results["steps"]["bringup"].failed_qids() == ["3"]
    assert results["candidate_qids"] == kept
    assert results["steps"]["after"].all_qids() == kept


@pytest.mark.usefixtures("scans")
@pytest.mark.parametrize("filtered", [False, True], ids=["first", "after-a-filter"])
def test_rounds_that_part_a_mux_from_its_representative_stop_the_run_before_it_reserves(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, *, filtered: bool
) -> None:
    monkeypatch.setattr(spec_runner, "is_mux_task", lambda name, _backend: name == MuxScan.name)
    runtime = lab.runtime()
    scan = {"step_id": "scan", "tasks": MUX_SCAN["tasks"], "rounds": [["0", "2"], ["1", "3"]]}
    before = (amplitude("before"), {"type": "FilterByStatus"}) if filtered else ()
    raw = {
        "spec_version": 4,
        "targets": {"qids": QUBITS},
        "steps": [*before, {"type": "OneQubit", **scan}],
    }

    with pytest.raises(ValueError, match=r"'scan' runs \['1'\] in another round than their"):
        run_pipeline(lab, raw, runtime=runtime)

    assert lab.execution_ids() == [] and lab.backend.events == []
    assert lab.lock.try_lock_calls == []


@pytest.mark.usefixtures("scans")
@pytest.mark.parametrize("kind", ["BringUp", "OneQubit"])
def test_a_mux_level_step_on_a_standalone_qubit_is_refused_before_anything_runs(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # The lab's tasks are in no plugin, where preflight looks their MUX level up.
    monkeypatch.setattr(spec_runner, "is_mux_task", lambda name, _backend: name == MuxScan.name)
    runtime = CalibrationRuntime(
        settings_of(),
        repositories=lab.repositories(),
        mux_mapping=MuxMapping.from_groups({0: ["0", "1"]}, known_qids=QUBITS),
    )
    raw = {**mux_spec({**MUX_SCAN, "type": kind}), "targets": {"qids": QUBITS}}

    with pytest.raises(ValueError, match=r"cannot target standalone qubits \['2', '3'\]"):
        run_pipeline(lab, raw, runtime=runtime)

    assert lab.execution_ids() == [] and lab.backend.events == []
    assert lab.lock.locked is False
