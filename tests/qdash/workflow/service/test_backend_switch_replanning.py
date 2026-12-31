"""A ConfigureAll that selects another layout changes the backend a run plans with.

Every step after it is planned, lowered, batched and scheduled for the new backend: its
wiring, resource claims and batch bounds. What ran before it stays as it was. The mock
backends describe themselves per layout, as an instance (QM's QuAM state) or through a
wiring file (Qubex's ``wiring.yaml``).
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

import pytest
import yaml
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BatchCapability,
    CalibrationNoteCapability,
    TargetPlan,
    WiringCapability,
)
from qdash.plugin_sdk.wiring import WiringIR
from qdash.repository.calibration_state import CalibrationTarget
from qdash.workflow.backends import registry as backend_registry
from qdash.workflow.execution import segment_runner
from qdash.workflow.execution.segment_runner import NOTE_RUNTIME_KEY, TARGET_PLAN_NOTE_KEY
from qdash.workflow.execution.session import ExecutionSession
from qdash.workflow.planning import lowering
from qdash.workflow.service import spec_runner
from qdash.workflow.service.barriers import ConfigureAll
from qdash.workflow.service.worker_factory import RuntimeWorkerFactory

from ..core.fakes import FREQ, FakeModes
from . import test_spec_runner as runs

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, TargetPlanRequest, TaskDescriptorProtocol
    from qdash.workflow.core import Claim, Device

lab = runs.lab

OLD, NEW = "unset", "ge-ef-cr"
BOUNDS = {OLD: 4, NEW: 2}
"""The most qubits one batch holds in each layout."""


@dataclass(frozen=True)
class NewLayoutOnly(BackendCapability):
    """What a backend offers only in the new layout."""


@dataclass(frozen=True)
class ChipNote(CalibrationNoteCapability):
    """A backend's calibration note: which layout's backend published which task's result."""

    mode: str
    entries: list[tuple[str, str, str | None]]

    @override
    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
        task: TaskDescriptorProtocol | None = None,
    ) -> None:
        self.entries.append((self.mode, type(task).__name__, qid))


class LayoutBackend(runs.ParityBackend):
    """A mock backend whose capabilities depend on the layout it was built for."""

    capabilities: ClassVar[tuple[Any, ...]] = ()
    note: ClassVar[list[tuple[str, str, str | None]]] = []

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        extra = (NewLayoutOnly(),) if self.mode == NEW else ()
        return (
            FakeModes(),
            BatchCapability(max_one_qubit_batch=BOUNDS[self.mode]),
            ChipNote(self.mode, self.note),
            *extra,
        )

    def describe_wiring(self, chip_id: str) -> WiringIR | None:
        """Two MUXes on readouts of their own, which the new layout merges into one."""
        readout = {OLD: ("readout-0", "readout-1"), NEW: ("merged", "merged")}[self.mode]
        return WiringIR(
            qubit_resources={qid: [f"drive-{qid}"] for qid in runs.QUBITS},
            mux_resources={mux: [resource] for mux, resource in enumerate(readout)},
        )


class _WiringLoader(Protocol):
    def __call__(self, chip_id: str) -> WiringIR | None: ...


def _no_wiring(chip_id: str) -> WiringIR | None:
    return None


class _InstanceWiring:
    """``load_wiring_ir`` that describes a backend instance's wiring and no class's."""

    def __get__(self, backend: LayoutBackend | None, owner: type[LayoutBackend]) -> _WiringLoader:
        return _no_wiring if backend is None else backend.describe_wiring


class InstanceWired(LayoutBackend):
    """As QM: the wiring comes from the options the instance was built with."""

    load_wiring_ir = _InstanceWiring()


@dataclass(frozen=True)
class LayoutFile(WiringCapability):
    path: Path

    @override
    def wiring_config_path(self, chip_id: str) -> Path:
        return self.path


class FileWired(LayoutBackend):
    """As Qubex: the wiring is a ``wiring.yaml`` its capability names."""

    directory: ClassVar[Path]

    @classmethod
    @override
    def load_wiring_ir(cls, chip_id: str) -> WiringIR | None:
        return None

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (*super().get_capabilities(), LayoutFile(self.directory / f"{self.mode}.yaml"))


@dataclass
class SpyPlanner:
    """Runs every candidate, keeping what each request said about the chip."""

    name: str = "spy"
    supported_kinds: frozenset[Any] = frozenset({"one_qubit"})
    requests: list[TargetPlanRequest] = field(default_factory=list)

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        self.requests.append(request)
        return TargetPlan(request.candidate_targets or tuple(sorted(request.candidate_qids)))


@dataclass
class Watched:
    """What a run planned with, and the session it ran on."""

    planner: SpyPlanner = field(default_factory=SpyPlanner)
    lowered: list[tuple[Any, Any, frozenset[str]]] = field(default_factory=list)
    """Of each lowering: the backend, its planning context, and the steps already run."""
    segments: list[tuple[Any, Any, Any]] = field(default_factory=list)
    """Of each calibration segment run: the session's backend, device and profile."""
    replaced: list[Any] = field(default_factory=list)
    wirings: list[Any] = field(default_factory=list)
    """The backend of each wiring load."""


@pytest.fixture
def watched(monkeypatch: pytest.MonkeyPatch) -> Watched:
    found = Watched()
    lower, load = segment_runner.lower_calibration_spec, lowering.load_wiring

    def lower_spec(*args: Any, **kwargs: Any) -> Any:
        found.lowered.append((kwargs["backend"], kwargs["planning"], frozenset(kwargs["ran"])))
        return lower(*args, **kwargs)

    def load_wiring(backend: BaseBackend, chip_id: str) -> WiringIR | None:
        found.wirings.append(backend)
        return load(backend, chip_id)

    class WatchedSession(ExecutionSession):
        @override
        def run(self, *args: Any, **kwargs: Any) -> Any:
            found.segments.append((self.backend, self.device, self.profile))
            return super().run(*args, **kwargs)

        @override
        def replace_backend(self, backend: BaseBackend) -> None:
            found.replaced.append(backend)
            super().replace_backend(backend)

    monkeypatch.setattr(segment_runner, "lower_calibration_spec", lower_spec)
    monkeypatch.setattr(lowering, "load_wiring", load_wiring)
    monkeypatch.setattr(spec_runner, "load_wiring", load_wiring)
    monkeypatch.setattr(spec_runner, "ExecutionSession", WatchedSession)
    return found


@pytest.fixture(params=[InstanceWired, FileWired], ids=["instance-wired", "file-wired"])
def layouts(
    request: pytest.FixtureRequest,
    lab: runs.Lab,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> type[LayoutBackend]:
    """The mock backend class the lab's run is on."""
    for mode, modules in {OLD: ("RA", "RB"), NEW: ("RA", "RA")}.items():
        rows = [
            {
                "mux": mux,
                "read_out": f"{module}-{mux}",
                "ctrl": [f"C{2 * mux}-0", f"C{2 * mux + 1}-0"],
            }
            for mux, module in enumerate(modules)
        ]
        (tmp_path / f"{mode}.yaml").write_text(yaml.safe_dump({runs.CHIP: rows}))
    monkeypatch.setattr(FileWired, "directory", tmp_path, raising=False)
    monkeypatch.setattr(LayoutBackend, "note", [])
    kind = request.param
    assert issubclass(kind, LayoutBackend)
    use_backend(lab, runs.BACKEND, kind)
    return kind


def use_backend(lab: runs.Lab, name: str, kind: type[LayoutBackend]) -> None:
    backend_registry.register_backend(name, kind, overwrite=True)
    lab.backend = kind()


def one_qubit(step: str, task: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"type": "OneQubit", "step_id": step, "scheduler": "spy", "tasks": [task], **fields}


AMPLITUDE = {"name": "CheckAmplitude", "call_id": "amp"}
SHIFT = {"name": "CheckFreq", "call_id": "shift", "run": {"detuning": 0.01}}
SELECT_LAYOUT = {
    "type": "ConfigureAll",
    "call": {"name": "ConfigureAll", "run": {"configuration_mode": NEW}},
}
SWITCHED: dict[str, Any] = {
    "spec_version": 3,
    "targets": {"qids": runs.QUBITS},
    "steps": [
        one_qubit("before", AMPLITUDE, batch=True),
        one_qubit("shift", SHIFT),
        SELECT_LAYOUT,
        one_qubit("after", AMPLITUDE, batch=True),
    ],
}


def run_watched(lab: runs.Lab, watched: Watched, raw: dict[str, Any], **options: Any) -> Any:
    return runs.run_pipeline(lab, raw, planners={"spy": watched.planner}, **options)


def batches(backend: Any) -> list[tuple[str, ...]]:
    return sorted(event[2] for event in backend.events if event[0] == "batch")


def readout(device: Device, qid: str) -> frozenset[Claim]:
    claims = device.claims_for(qid, "readout")
    assert claims is not None and len(claims) > 0
    return claims


def test_steps_after_a_layout_switch_run_as_the_new_backend_allows(
    lab: runs.Lab, watched: Watched, layouts: type[LayoutBackend]
) -> None:
    run = run_watched(lab, watched, SWITCHED)

    old, [new] = lab.backend, watched.replaced
    assert (
        isinstance(new, layouts) and new is not old and (new.mode, lab.backend.mode) == (NEW, OLD)
    )
    assert run.results["steps"]["after"].successful_qids() == runs.QUBITS
    # Lowered for the backend each step runs on, once more after the switch.
    assert [(backend, ran) for backend, _planning, ran in watched.lowered] == [
        (old, frozenset()),
        (new, frozenset({"before", "shift", "configure_all"})),
    ]
    # The session's claims and bounds followed.
    before, after = watched.segments
    assert before[0] is old and after[0] is new
    assert (before[2].max_batch_size, after[2].max_batch_size) == (BOUNDS[OLD], BOUNDS[NEW])
    assert not readout(before[1], "0") & readout(before[1], "2")
    assert readout(after[1], "0") & readout(after[1], "2")
    # No batch exceeds the bound of the backend that measured it.
    assert batches(old) == [("0", "1", "2", "3")]
    assert batches(new) == [("0", "1"), ("2", "3")]
    # The merged readout keeps the new layout's batches apart, whatever workers are free.
    note = lab.execution(run.outcome.execution_ids[-1]).note[NOTE_RUNTIME_KEY]
    assert note["batches_executed"] == 2 and note["peak_concurrency"] == 1


def test_a_planner_after_a_layout_switch_is_told_of_the_new_backend(
    lab: runs.Lab, watched: Watched, layouts: type[LayoutBackend]
) -> None:
    run_watched(lab, watched, SWITCHED)

    [new] = watched.replaced
    contexts = [planning for _backend, planning, _ran in watched.lowered]
    assert [context.backend for context in contexts] == [lab.backend, new]
    first, last = watched.planner.requests[0], watched.planner.requests[-1]
    for request, backend in ((first, lab.backend), (last, new)):
        assert request.wiring is not None
        assert request.wiring == lowering.load_wiring(backend, runs.CHIP)
        assert request.backend_capabilities == {
            type(capability).__name__ for capability in backend.get_capabilities()
        }
    assert first.wiring != last.wiring
    assert last.backend_capabilities - first.backend_capabilities == {"NewLayoutOnly"}
    assert last.candidate_qids == frozenset(runs.QUBITS)


def test_a_layout_switch_keeps_what_ran_before_it(
    lab: runs.Lab,
    watched: Watched,
    layouts: type[LayoutBackend],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept: list[Any] = []
    configure = ConfigureAll.execute

    def recorded() -> dict[str, Any]:
        execution_id = lab.execution_ids()[0]
        return deepcopy(
            {
                "execution": lab.execution(execution_id).model_dump(),
                "rows": lab.history.rows(execution_id),
                "note": layouts.note[:8],
            }
        )

    def execute(self: ConfigureAll, session: Any, targets: Any, ctx: Any) -> Any:
        kept.append((recorded(), deepcopy(ctx.step_results["before"])))
        return configure(self, session, targets, ctx)

    monkeypatch.setattr(ConfigureAll, "execute", execute)

    run = run_watched(lab, watched, SWITCHED)

    # The step that ran keeps its Execution (target plan, results), history and result.
    [(before, result)] = kept
    assert before == recorded() and run.results["steps"]["before"] == result
    assert before["execution"]["note"][TARGET_PLAN_NOTE_KEY]["before"]["selected_targets"] == (
        runs.QUBITS
    )
    assert len(before["rows"]) == 8
    # The planner sees what the first step and the ConfigureAll wrote, and so do the tasks.
    state = watched.planner.requests[-1].calibration_state
    for qid, frequency in runs.RISING.items():
        shifted = round(frequency + 0.01, 9)
        assert state[qid][FREQ]["value"] == shifted
        assert state[qid]["bias"]["value"] == 0.25
        target = CalibrationTarget(runs.PROJECT, runs.CHIP, qid, "qubit")
        written = lab.store.read_parameters(target)
        assert written is not None
        assert written["amplitude"]["value"] == round(shifted / 10, 9)
    # The calibration note keeps the old backend's entries; the new one adds its own.
    assert {(mode, task) for mode, task, _qid in layouts.note[:8]} == {
        (OLD, "CheckAmplitude"),
        (OLD, "CheckFreq"),
    }
    assert sorted(layouts.note[8:]) == [(NEW, "CheckAmplitude", qid) for qid in runs.QUBITS]


@pytest.mark.parametrize(
    ("threshold", "kept", "sessions"),
    [
        (0.1, runs.QUBITS, 1),
        # A session is set up for its targets: fewer of them need a new one, on the same
        # backend.
        (0.505, ["1", "2", "3"], 2),
    ],
    ids=["keeps-every-qubit", "drops-one"],
)
def test_filters_load_no_wiring_and_replace_no_backend(
    lab: runs.Lab,
    watched: Watched,
    layouts: type[LayoutBackend],
    threshold: float,
    kept: list[str],
    sessions: int,
) -> None:
    raw = {
        **SWITCHED,
        "steps": [
            one_qubit("before", AMPLITUDE, batch=True),
            {"type": "FilterByStatus", "step": "before"},
            {
                "type": "FilterByMetric",
                "step": "before",
                "call_id": "amp",
                "metric": "amplitude",
                "threshold": threshold,
            },
            one_qubit("after", AMPLITUDE, batch=True),
        ],
    }

    run = run_watched(lab, watched, raw)

    assert run.results["candidate_qids"] == kept
    # Planned again after each filter, on what was loaded when the run started: once for
    # the session's device and once for the planners.
    assert len(watched.lowered) == 3
    assert {id(backend) for backend, _planning, _ran in watched.lowered} == {id(lab.backend)}
    assert len({id(planning.wiring) for _backend, planning, _ran in watched.lowered}) == 1
    assert watched.lowered[-1][1].candidate_qids == frozenset(kept)
    assert watched.wirings == [lab.backend] * 2
    assert watched.replaced == []
    assert len({id(device) for _backend, device, _profile in watched.segments}) == 1
    assert {backend for _event, backend, _mode in runs.SESSIONS} == {id(lab.backend)}
    assert [event for event, _backend, _mode in runs.SESSIONS].count("connect") == sessions


class UnreadableNewWiring(InstanceWired):
    """A backend whose new layout's wiring cannot be read, and that closes only once."""

    @override
    def describe_wiring(self, chip_id: str) -> WiringIR | None:
        if self.mode == NEW:
            raise OSError("the new wiring is unreadable")
        return super().describe_wiring(chip_id)

    @override
    def disconnect(self) -> None:
        closed = ("disconnect",) in self.events
        super().disconnect()
        if closed:
            raise RuntimeError("the session is already closed")


def test_a_failed_switch_closes_the_old_backend_once_and_raises_its_own_error(
    lab: runs.Lab, watched: Watched
) -> None:
    use_backend(lab, runs.BACKEND, UnreadableNewWiring)

    with pytest.raises(OSError, match="the new wiring is unreadable"):
        run_watched(lab, watched, SWITCHED)

    # Closed by the run's teardown, after everything it measured; no other backend was used.
    assert {backend for _event, backend, _mode in runs.SESSIONS} == {id(lab.backend)}
    events = [event for event, _backend, _mode in runs.SESSIONS]
    assert events.count("disconnect") == 1 and events[-1] == "disconnect"
    assert lab.lock.locked is False


def test_a_failed_switch_leaves_dask_workers_their_factory(
    lab: runs.Lab, watched: Watched, tmp_path: Path
) -> None:
    from qdash.workflow.execution.dask_executor import (
        DaskBatchExecutor,
        DaskBatchOutcome,
        DaskOpOutcome,
    )

    class Measured(DaskBatchExecutor):
        """Reports every target of a batch measured, without a cluster."""

        @override
        def submit(self, request: Any, *, workers: Any = None) -> Any:
            return object()

        @override
        def outcome(self, request: Any, future: Any) -> DaskBatchOutcome:
            ops = tuple(DaskOpOutcome(site, True, task_id=f"t-{site}") for site in request.sites)
            return DaskBatchOutcome(request.batch_id, 4242, ops=ops)

    use_backend(lab, runs.BACKEND, UnreadableNewWiring)
    initial = RuntimeWorkerFactory.of(runs.worker_spec(), runs.QUBITS)
    remote = Measured(None, initial, str(tmp_path))

    with pytest.raises(OSError, match="the new wiring is unreadable"):
        run_watched(lab, watched, SWITCHED, in_process=False, batch_executor=remote)

    assert len(watched.replaced) == 1
    assert remote.worker_factory is initial


def test_dask_workers_resume_on_the_backend_the_run_plans_with(
    lab: runs.Lab, watched: Watched, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    distributed = pytest.importorskip("distributed")

    from qdash.workflow.execution.dask_executor import DaskBatchExecutor
    from qdash.workflow.execution.execution_fence import execution_fence_dir

    from ..execution._dask_fakes import SharedCalibrationStateStore, read_log
    from ._spec_runner_fakes import LAB_BACKEND, LabWorkerFactory, configuration_mode

    store = SharedCalibrationStateStore(str(tmp_path / "store.json"))
    for qid, value in runs.RISING.items():
        target = CalibrationTarget(runs.PROJECT, runs.CHIP, qid, "qubit")
        store.seed(target, {FREQ: {"value": value, "unit": ""}})
    lab.store = store
    use_backend(lab, LAB_BACKEND, InstanceWired)

    def factory_of(spec: Any, qids: Any) -> LabWorkerFactory:
        return replace(
            LabWorkerFactory.of(spec, qids),
            store_path=str(tmp_path / "store.json"),
            history_path=str(tmp_path / "history"),
            log_path=str(tmp_path / "log"),
        )

    monkeypatch.setattr(spec_runner, "RuntimeWorkerFactory", SimpleNamespace(of=factory_of))
    runtime = lab.runtime(backend_name=LAB_BACKEND)
    factory = factory_of(runs.worker_spec(), runs.QUBITS)
    initial = replace(
        factory,
        spec_json=factory.spec.model_copy(
            update={"settings": runs.settings_of(backend_name=LAB_BACKEND).for_worker()}
        ).model_dump_json(),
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
        DaskBatchExecutor(client, initial, fences) as remote,
    ):
        run = run_watched(
            lab, watched, SWITCHED, runtime=runtime, in_process=False, batch_executor=remote
        )
        resumed: Any = remote.worker_factory

    assert run.results["steps"]["after"].successful_qids() == runs.QUBITS
    [new] = watched.replaced
    assert new.mode == NEW and resumed != initial
    assert resumed.spec.settings.configuration_mode == NEW
    log = [event[2:] for event in read_log(str(tmp_path / "log"))]
    switch = next(i for i, event in enumerate(log) if event[0] == "connect" and event[2] == NEW)
    # The old session closed before the new one opened, and the worker measured batches as
    # large as the backend the run planned with allows.
    assert [event[0] for event in log[:switch]][-1] == "disconnect"
    assert [event[2] for event in log[:switch] if event[0] == "batch"] == [runs.QUBITS]
    assert sorted(event[2] for event in log[switch:] if event[0] == "batch") == [
        ["0", "1"],
        ["2", "3"],
    ]
    assert configuration_mode(None) == OLD
