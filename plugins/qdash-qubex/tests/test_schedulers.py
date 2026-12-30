"""The Qubex target planners: what they select, why they leave targets out, and how they
match QDash's V1 ``CRScheduler`` and one-qubit ordering strategies on the same chip."""

from __future__ import annotations

import ast
import importlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

import pytest
import yaml
from typing_extensions import override

import qdash.plugin_sdk as plugin_sdk
import qdash_qubex.plugin as plugin_module
from qdash.common.config.topology import QubitPosition
from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    ExcludedTarget,
    OutputParameterSpec,
    ParameterModel,
    PostProcessResult,
    RunResult,
    TargetPlan,
    TargetPlanRequest,
    TopologyView,
)
from qdash.repository.calibration_state import CalibrationTarget, InMemoryCalibrationStateStore
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.execution import InMemoryExecutionRepository
from qdash.repository.inmemory.task_result_history import InMemoryTaskResultHistoryRepository
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.scheduler.cr.plugins import (
    CandidateQubitFilter,
    FidelityFilter,
    FrequencyDirectionalityFilter,
)
from qdash.workflow.engine.scheduler.cr.scheduler import CRScheduler
from qdash.workflow.engine.scheduler.cr.utils import (
    infer_direction_from_design,
    split_fast_slow_pairs,
)
from qdash.workflow.engine.scheduler.one_qubit.plugins import (
    CheckerboardOrderingStrategy,
    DefaultOrderingStrategy,
    OrderingContext,
)
from qdash.workflow.engine.scheduler.registry import (
    SchedulerRegistrationError,
    available_scheduler_plugins,
    get_target_planner,
    list_target_planners,
    resolve_target_planner,
)
from qdash.workflow.engine.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.v2_bridge import V2ExecutionSession
from qdash.workflow.engine.v2_graph import run_target_planner, validate_target_plan
from qdash.workflow.v2 import StepPlanInput, TaskCall, plan_from_steps
from qdash_qubex.backend import QubexBackend, adapter
from qdash_qubex.plugin import PLUGIN
from qdash_qubex.schedulers import (
    QubexCheckerboardTargetPlanner,
    QubexCRTargetPlanner,
    QubexLocalSlotTargetPlanner,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from qdash.workflow.engine.scheduler.cr.types import CRScheduleResult

CHIP = "chip"
QUBITS = tuple(str(qid) for qid in range(13))
# Qubits 0 to 11 sit on the wired MUXes 0 to 2 of the legacy layout (MUX N holds 4N..4N+3);
# qubit 12 is on MUX 3, which the wiring leaves out.
QID_TO_MUX = {str(qid): qid // 4 for qid in range(12)}
WIRING = [
    {"mux": mux, "read_out": f"R{mux}", "ctrl": [f"C{4 * mux + slot}" for slot in range(4)]}
    for mux in range(3)
]
# Lattice neighbours on the legacy 8x8 grid, each listed once; every one joins a qubit of
# the low design frequency group to one of the high group.
EDGES = (
    ("0", "1"), ("1", "4"), ("4", "5"), ("5", "8"), ("8", "9"), ("9", "12"),
    ("2", "3"), ("3", "6"), ("6", "7"), ("7", "10"), ("10", "11"),
    ("0", "2"), ("1", "3"), ("4", "6"), ("5", "7"), ("8", "10"), ("9", "11"),
)  # fmt: skip
COUPLINGS = tuple(
    pair for control, target in EDGES for pair in ((control, target), (target, control))
)
# No two neighbours share a frequency, so every coupling has a measured direction.
FREQUENCIES = {qid: 7.0 + (int(qid) * 37 % 11) / 10 for qid in QUBITS}
FIDELITIES = dict.fromkeys(QUBITS, 0.99) | {"3": 0.9, "8": 0.94}


def qubit_data(*, frequencies: bool = True) -> dict[str, dict[str, Any]]:
    """Each qubit's stored parameters, as V1 reads them from its qubit documents; qubit 5
    has no fidelity."""
    data: dict[str, dict[str, Any]] = {}
    for qid in QUBITS:
        data[qid] = {}
        if frequencies:
            data[qid]["qubit_frequency"] = {"value": FREQUENCIES[qid], "unit": "GHz"}
        if qid != "5":
            data[qid]["x90_gate_fidelity"] = {"value": FIDELITIES[qid], "unit": ""}
    return data


def v1_scheduler(
    tmp_path: Path, data: Mapping[str, Mapping[str, Any]], designed: Iterable[tuple[str, str]] = ()
) -> CRScheduler:
    """V1's ``CRScheduler`` on the chip, as its own tests set it up, with the topology's
    ``checkerboard_cr`` directions when ``designed`` lists any."""
    wiring = tmp_path / "wiring.yaml"
    wiring.write_text(yaml.safe_dump({CHIP: WIRING}))
    scheduler = CRScheduler(username="alice", chip_id=CHIP, wiring_config_path=str(wiring))
    chip = MagicMock(project_id="project", topology_id=None)
    scheduler._chip = chip
    scheduler._qubit_models = {qid: MagicMock(data=dict(fields)) for qid, fields in data.items()}
    scheduler._coupling_ids = [f"{control}-{target}" for control, target in COUPLINGS]
    designed = tuple(designed)
    if designed:
        scheduler._topology = MagicMock(
            direction_convention="checkerboard_cr",
            couplings=[[int(control), int(target)] for control, target in designed],
        )
    return scheduler


def cr_request(
    data: Mapping[str, Mapping[str, Any]],
    *,
    candidates: Iterable[str] = QUBITS,
    designed: Iterable[tuple[str, str]] = (),
    targets: Iterable[str] = (),
    **options: Any,
) -> TargetPlanRequest:
    """The same chip as V2 asks a planner about it."""
    topology = TopologyView(
        qubits=QUBITS,
        couplings=COUPLINGS,
        design_directions=dict.fromkeys(designed, "checkerboard_cr"),
    )
    return TargetPlanRequest(
        CHIP,
        "two_qubit",
        ("CheckCR",),
        candidate_targets=tuple(targets),
        candidate_qids=frozenset(candidates),
        topology=topology,
        qid_to_mux=QID_TO_MUX,
        calibration_state=data,
        options=options,
    )


def v1_pairs(result: CRScheduleResult) -> list[str]:
    return [f"{control}-{target}" for group in result.parallel_groups for control, target in group]


def assert_matches_v1(plan: TargetPlan, result: CRScheduleResult) -> None:
    pairs = v1_pairs(result)
    fast, slow = split_fast_slow_pairs(pairs, QID_TO_MUX)
    assert set(plan.selected_targets) == set(pairs)
    assert plan.selected_targets == (*sorted_like(plan, fast), *sorted_like(plan, slow))
    assert {p for p, rank in plan.priorities.items() if rank == 10} == set(fast)
    assert {p for p, rank in plan.priorities.items() if rank == 0} == set(slow)
    assert (plan.metadata["fast_pairs"], plan.metadata["slow_pairs"]) == (len(fast), len(slow))


def sorted_like(plan: TargetPlan, pairs: Iterable[str]) -> list[str]:
    wanted = set(pairs)
    return [pair for pair in plan.selected_targets if pair in wanted]


# --- CR couplings: parity with V1 ---------------------------------------------------------


@pytest.mark.parametrize("inverse", [False, True])
@pytest.mark.parametrize(
    ("measured", "designed", "method"),
    [
        (True, (), "measured"),
        (False, (), "design_based"),
        # The topology's directions win over measured frequencies, as in V1.
        (True, EDGES, "topology"),
    ],
)
def test_cr_selection_matches_v1(
    tmp_path: Path,
    inverse: bool,
    measured: bool,
    designed: tuple[tuple[str, str], ...],
    method: str,
) -> None:
    data = qubit_data(frequencies=measured)
    v1 = v1_scheduler(tmp_path, data, designed).generate(
        candidate_qubits=list(QUBITS), inverse=inverse
    )

    plan = run_target_planner(
        QubexCRTargetPlanner(), cr_request(data, designed=designed, inverse=inverse)
    )

    assert v1.metadata["direction_method"] == plan.metadata["direction_method"] == method
    assert_matches_v1(plan, v1)
    assert plan.ordering_groups is None
    # Qubit 12 is on no wired MUX: V1 drops its couplings, and V2 says why.
    unwired = {e.target: e.reason for e in plan.excluded if "12" in e.target.split("-")}
    assert unwired
    assert all("no wired MUX" in reason for reason in unwired.values())


def test_cr_selection_on_candidate_qubits_matches_v1(tmp_path: Path) -> None:
    data = qubit_data()
    candidates = ["0", "1", "2", "3", "4", "5"]
    v1 = v1_scheduler(tmp_path, data).generate(candidate_qubits=candidates)

    plan = run_target_planner(QubexCRTargetPlanner(), cr_request(data, candidates=candidates))

    assert_matches_v1(plan, v1)
    left_out = {e.target: e.reason for e in plan.excluded}
    assert left_out["5-8"] == "qubits ['8'] are not candidate qubits"


def test_cr_fidelity_threshold_matches_v1(tmp_path: Path) -> None:
    data = qubit_data()
    v1 = v1_scheduler(tmp_path, data).generate_with_plugins(
        filters=[
            CandidateQubitFilter(list(QUBITS)),
            FrequencyDirectionalityFilter(use_design_based=False),
            FidelityFilter(min_fidelity=0.95, fidelity_key="x90_gate_fidelity"),
        ]
    )

    plan = run_target_planner(QubexCRTargetPlanner(), cr_request(data, min_1q_fidelity=0.95))

    assert_matches_v1(plan, v1)
    reasons = {e.target: e.reason for e in plan.excluded}
    assert reasons["1-3"] == "qubit 3 x90_gate_fidelity 0.9 is below 0.95"
    assert reasons["4-5"] == "qubit 5 has no x90_gate_fidelity"
    # The alias names the same threshold.
    alias = run_target_planner(QubexCRTargetPlanner(), cr_request(data, fidelity_threshold=0.95))
    assert alias.selected_targets == plan.selected_targets


# --- CR couplings: fast before slow, never a wave barrier by default ----------------------


def test_fast_couplings_rank_first_without_a_barrier() -> None:
    plan = run_target_planner(QubexCRTargetPlanner(), cr_request(qubit_data()))

    fast = [pair for pair in plan.selected_targets if plan.priorities[pair] == 10]
    slow = [pair for pair in plan.selected_targets if plan.priorities[pair] == 0]
    assert fast and slow
    assert all(QID_TO_MUX[p.split("-")[0]] == QID_TO_MUX[p.split("-")[1]] for p in fast)
    assert all(QID_TO_MUX[p.split("-")[0]] != QID_TO_MUX[p.split("-")[1]] for p in slow)
    assert plan.ordering_groups is None
    assert plan.metadata["planner_name"] == "qubex-cr"
    assert plan.metadata["direction"] == "forward"


def test_strict_phase_order_runs_every_fast_coupling_first() -> None:
    plain = run_target_planner(QubexCRTargetPlanner(), cr_request(qubit_data()))

    strict = run_target_planner(
        QubexCRTargetPlanner(), cr_request(qubit_data(), strict_phase_order=True)
    )

    fast = tuple(pair for pair in plain.selected_targets if plain.priorities[pair] == 10)
    slow = tuple(pair for pair in plain.selected_targets if plain.priorities[pair] == 0)
    assert strict.ordering_groups == (fast, slow)
    # Only fast couplings selected: one group, no empty one.
    only_fast = run_target_planner(
        QubexCRTargetPlanner(),
        cr_request(qubit_data(), targets=fast[:2], strict_phase_order=True),
    )
    assert only_fast.ordering_groups == (fast[:2],)


# --- CR couplings: listed couplings -------------------------------------------------------


def test_listed_couplings_run_as_listed() -> None:
    # 1-0 runs high to low by measured frequency: listed, it runs anyway.
    listed = ("1-0", "4-5", "5-8")

    plan = run_target_planner(QubexCRTargetPlanner(), cr_request(qubit_data(), targets=listed))

    assert set(plan.selected_targets) == set(listed)
    assert plan.metadata["direction_method"] == "explicit"
    assert plan.metadata["direction"] == "as_listed"


@pytest.mark.parametrize("options", [{"inverse": True}, {"direction": "reverse"}])
def test_listed_couplings_are_never_reversed(options: dict[str, Any]) -> None:
    request = cr_request(qubit_data(), targets=("0-1",), **options)

    with pytest.raises(ValueError, match="never reverses them"):
        run_target_planner(QubexCRTargetPlanner(), request)


def test_listed_couplings_as_listed_refuse_inverse() -> None:
    request = cr_request(qubit_data(), targets=("0-1",), direction="as_listed", inverse=True)

    with pytest.raises(ValueError, match="never reverses them"):
        run_target_planner(QubexCRTargetPlanner(), request)


def test_listed_couplings_may_be_filtered_by_direction() -> None:
    data = qubit_data()
    forward = FREQUENCIES["0"] < FREQUENCIES["1"]
    pair, other = ("0-1", "1-0") if forward else ("1-0", "0-1")

    plan = run_target_planner(
        QubexCRTargetPlanner(), cr_request(data, targets=(pair, other), direction="forward")
    )

    assert plan.selected_targets == (pair,)
    [left_out] = plan.excluded
    assert left_out.target == other and "runs forward only as" in left_out.reason


def test_contradicting_direction_options_are_refused() -> None:
    with pytest.raises(ValueError, match="contradict"):
        run_target_planner(
            QubexCRTargetPlanner(), cr_request(qubit_data(), inverse=True, direction="forward")
        )
    with pytest.raises(ValueError, match="direction"):
        run_target_planner(QubexCRTargetPlanner(), cr_request(qubit_data(), direction="sideways"))


# --- CR couplings: why a coupling is left out ---------------------------------------------


def test_a_coupling_without_a_measured_direction_is_left_out_with_why() -> None:
    data = qubit_data()
    del data["4"]["qubit_frequency"]
    data["9"]["qubit_frequency"] = data["8"]["qubit_frequency"]

    plan = run_target_planner(QubexCRTargetPlanner(), cr_request(data))

    reasons = {e.target: e.reason for e in plan.excluded}
    assert reasons["4-5"] == reasons["5-4"] == "qubit 4 has no measured qubit_frequency"
    assert reasons["8-9"] == "both qubits have the same measured qubit_frequency"
    assert not {"4-5", "5-4", "8-9", "9-8"} & set(plan.selected_targets)


def test_a_coupling_off_the_design_directions_is_left_out_with_why() -> None:
    designed = [edge for edge in EDGES if edge != ("8", "9")]

    plan = run_target_planner(QubexCRTargetPlanner(), cr_request(qubit_data(), designed=designed))

    reasons = {e.target: e.reason for e in plan.excluded}
    assert reasons["8-9"] == "the topology gives the coupling no design direction"
    assert reasons["1-0"] == "by the topology's design, 1-0 runs forward only as 0-1"


def test_a_request_offering_nothing_selects_nothing() -> None:
    request = cr_request(qubit_data(), candidates=())

    plan = run_target_planner(QubexCRTargetPlanner(), request)

    assert plan.selected_targets == () and plan.excluded == ()


def test_every_plan_passes_the_core_checks() -> None:
    request = cr_request(qubit_data(), min_1q_fidelity=0.95, strict_phase_order=True)
    planner = QubexCRTargetPlanner()

    assert validate_target_plan(planner, request, planner.plan(request)) is not None


# --- One-qubit slot orders: parity with V1 ------------------------------------------------

ONE_QUBIT = tuple(str(qid) for qid in range(12) if qid not in (2, 9))


def one_qubit_request(
    kind: str = "one_qubit", targets: Iterable[str] = (), **options: Any
) -> TargetPlanRequest:
    return TargetPlanRequest(
        CHIP,
        kind,  # ty: ignore[invalid-argument-type]
        ("CheckRabi",),
        candidate_targets=tuple(targets),
        candidate_qids=frozenset(ONE_QUBIT),
        qid_to_mux=QID_TO_MUX,
        options=options,
    )


def v1_rounds(strategy: DefaultOrderingStrategy | CheckerboardOrderingStrategy) -> tuple[Any, ...]:
    context = OrderingContext(chip_id=CHIP, grid_size=8, mux_grid_size=4, qid_to_mux=QID_TO_MUX)
    return tuple(map(tuple, strategy.generate_rounds([0, 1, 2], list(ONE_QUBIT), context)))


@pytest.mark.parametrize(
    ("planner", "strategy", "hint"),
    [
        (QubexLocalSlotTargetPlanner(), DefaultOrderingStrategy(), "slot"),
        (QubexCheckerboardTargetPlanner(), CheckerboardOrderingStrategy(), "checkerboard"),
    ],
)
def test_slot_rounds_match_v1(planner: Any, strategy: Any, hint: str) -> None:
    rounds = v1_rounds(strategy)

    strict = run_target_planner(planner, one_qubit_request(strict_rounds=True))
    plain = run_target_planner(planner, one_qubit_request())

    assert strict.ordering_groups == rounds
    assert plain.ordering_groups is None
    assert plain.selected_targets == tuple(qid for round_ in rounds for qid in round_)
    for index, round_ in enumerate(rounds):
        assert {plain.priorities[qid] for qid in round_} == {len(rounds) - index}
        assert {plain.batch_hints[qid] for qid in round_} == {f"{hint}-{index}"}


def test_a_qubit_on_no_mux_runs_last_and_alone() -> None:
    planner = QubexLocalSlotTargetPlanner()
    standalone = TargetPlanRequest(
        CHIP,
        "bringup",
        candidate_targets=("20", "0", "4"),
        candidate_qids=frozenset({"0", "4", "20"}),
        qid_to_mux=QID_TO_MUX,
        options={"strict_rounds": True},
    )

    plan = run_target_planner(planner, standalone)

    assert plan.selected_targets == ("0", "4", "20")
    assert plan.ordering_groups == (("0", "4"), ("20",))
    assert plan.priorities["20"] == 0 < plan.priorities["0"]
    assert "20" not in plan.batch_hints
    assert plan.metadata["standalone_qids"] == ("20",)


def test_a_one_qubit_step_leaves_out_what_it_may_not_run() -> None:
    plan = run_target_planner(
        QubexCheckerboardTargetPlanner(), one_qubit_request(targets=("0", "2", "1"))
    )

    assert plan.selected_targets == ("0", "1")
    assert plan.excluded == (ExcludedTarget("2", "not a candidate qubit"),)


def test_local_slots_may_be_given() -> None:
    # MUX 0 wired in reverse: qubit 3 is its slot 0.
    slots = {"0": 3, "1": 2, "2": 1, "3": 0}
    request = TargetPlanRequest(
        CHIP,
        "one_qubit",
        candidate_qids=frozenset({"0", "3", "4"}),
        qid_to_mux=QID_TO_MUX,
        options={"local_slots": slots, "strict_rounds": True},
    )

    plan = run_target_planner(QubexLocalSlotTargetPlanner(), request)

    assert plan.ordering_groups == (("3", "4"), ("0",))


# --- Discovery and the backend default ----------------------------------------------------


@pytest.mark.parametrize(
    ("name", "planner"),
    [
        ("qubex-cr", QubexCRTargetPlanner),
        ("qubex-local-slot", QubexLocalSlotTargetPlanner),
        ("qubex-checkerboard", QubexCheckerboardTargetPlanner),
    ],
)
def test_the_plugin_spec_registers_each_planner(name: str, planner: type) -> None:
    assert name in {scheduler.name for scheduler in PLUGIN.schedulers}

    found = get_target_planner(name)

    assert isinstance(found, planner) and found.name == name
    kind = next(iter(sorted(found.supported_kinds)))
    assert isinstance(resolve_target_planner(kind, name), planner)  # ty: ignore[invalid-argument-type]


def test_the_qubex_backend_plans_cr_couplings_by_default() -> None:
    assert isinstance(QubexBackend.default_target_planner("two_qubit"), QubexCRTargetPlanner)
    assert QubexBackend.default_target_planner("one_qubit") is None
    assert isinstance(
        resolve_target_planner("two_qubit", backend=QubexBackend), QubexCRTargetPlanner
    )
    assert resolve_target_planner("one_qubit", backend=QubexBackend).name == "identity"
    # A step naming a planner gets it, whatever its backend's default.
    named = resolve_target_planner("one_qubit", "qubex-local-slot", backend=QubexBackend)
    assert isinstance(named, QubexLocalSlotTargetPlanner)


def test_a_planner_for_another_kind_of_step_is_refused() -> None:
    with pytest.raises(SchedulerRegistrationError, match="does not plan 'one_qubit' steps"):
        resolve_target_planner("one_qubit", "qubex-cr")


# --- Running a plan through V2 ------------------------------------------------------------


class Lab(BaseBackend):
    """A backend that records the couplings it measured, in order."""

    name = "lab"

    def __init__(self) -> None:
        self.measured: list[str] = []

    @override
    def connect(self) -> None:
        """Nothing to connect to."""


class CheckCR(BaseTask):
    name = "CheckCR"
    backend = "lab"
    task_type = "coupling"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "cr_amplitude": OutputParameterSpec()
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, Lab)
        backend.measured.append(qid)
        return RunResult(raw_result=0.5)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"cr_amplitude": run_result.raw_result})


class History(InMemoryTaskResultHistoryRepository):
    def set_source_task_id(
        self, *, project_id: str | None, task_id: str, source_task_id: str
    ) -> None:
        """Not used by V2 runs."""


@pytest.mark.parametrize("strict", [False, True])
def test_a_cr_plan_runs_through_v2(tmp_path: Path, strict: bool) -> None:
    target_plan = run_target_planner(
        QubexCRTargetPlanner(),
        cr_request(qubit_data(), candidates=QUBITS[:8], strict_phase_order=strict),
    )
    step = StepPlanInput(
        step_id="cr",
        targets=target_plan.selected_targets,
        calls=(TaskCall("CheckCR", update_params=False),),
        is_two_qubit=True,
        rounds=target_plan.ordering_groups,
        priorities=target_plan.priorities,
        batch_hints=target_plan.batch_hints,
    )
    backend = Lab()
    plan = plan_from_steps([step], {"CheckCR": CheckCR}, name="cr", backend=backend)
    store = InMemoryCalibrationStateStore()
    for qid in QUBITS[:8]:
        store.seed(CalibrationTarget("project", CHIP, qid, "qubit"), {})
    session = V2ExecutionSession(
        backend,
        state_store=store,
        history=TaskHistoryRecorder(History(), InMemoryChipHistoryRepository()),
        username="alice",
        chip_id=CHIP,
        calib_dir=str(tmp_path),
        task_registry={"CheckCR": CheckCR},
        qid_to_mux=QID_TO_MUX,
    )
    record = ExecutionRecord.create(
        username="alice",
        execution_id="20261231-001",
        calib_data_path=str(tmp_path),
        chip_id=CHIP,
        project_id="project",
        repository=InMemoryExecutionRepository(),
    )
    record.save()

    summary = session.run(plan, execution_record=record)

    assert summary.ok
    assert sorted(backend.measured) == sorted(target_plan.selected_targets)
    fast = {pair for pair, rank in target_plan.priorities.items() if rank == 10}
    order = [pair in fast for pair in backend.measured]
    # Fast couplings first: by rank alone, or as a phase of their own.
    assert order == sorted(order, reverse=True)


# --- Stored values: models, units, and malformed targets ----------------------------------


def two_qubit_request(
    state: Mapping[str, Mapping[str, Any]],
    *,
    targets: tuple[str, ...] = (),
    qids: tuple[str, ...] = ("0", "1"),
    coordinates: Mapping[str, tuple[float, float]] | None = None,
    **options: Any,
) -> TargetPlanRequest:
    """Qubits 0 and 1 of MUX 0, coupled both ways."""
    topology = TopologyView(
        qubits=qids, couplings=(("0", "1"), ("1", "0")), coordinates=coordinates or {}
    )
    return TargetPlanRequest(
        CHIP,
        "two_qubit",
        candidate_targets=targets,
        candidate_qids=frozenset(qids),
        topology=topology,
        qid_to_mux=dict.fromkeys(qids, 0),
        calibration_state=state,
        options=options,
    )


def frequencies(q0: Any, q1: Any) -> dict[str, dict[str, Any]]:
    return {"0": {"qubit_frequency": q0}, "1": {"qubit_frequency": q1}}


def test_parameter_models_carry_the_measured_frequencies() -> None:
    state = frequencies(
        ParameterModel(value=6.0, unit="GHz"), ParameterModel(value=5.0, unit="GHz")
    )

    plan = run_target_planner(QubexCRTargetPlanner(), two_qubit_request(state))

    assert plan.metadata["direction_method"] == "measured"
    assert plan.selected_targets == ("1-0",)


def test_parameter_models_carry_the_fidelities() -> None:
    state = frequencies({"value": 5.0}, {"value": 6.0})
    state["0"]["x90_gate_fidelity"] = ParameterModel(value=0.98)
    state["1"]["x90_gate_fidelity"] = ParameterModel(value=0.9)

    plan = run_target_planner(
        QubexCRTargetPlanner(), two_qubit_request(state, min_1q_fidelity=0.95)
    )

    assert plan.selected_targets == ()
    assert {e.reason for e in plan.excluded} == {"qubit 1 x90_gate_fidelity 0.9 is below 0.95"}


@pytest.mark.parametrize(
    ("q0", "q1"),
    [
        ({"value": 6.0, "unit": "GHz"}, {"value": 5000.0, "unit": "MHz"}),
        ({"value": 6.0}, {"value": 5.5e9, "unit": "Hz"}),
        ({"value": 0.006, "unit": "THz"}, {"value": 5e6, "unit": "kHz"}),
        (6.0, ParameterModel(value=5000.0, unit="MHz")),
    ],
)
def test_frequencies_compare_in_one_unit(q0: Any, q1: Any) -> None:
    plan = run_target_planner(QubexCRTargetPlanner(), two_qubit_request(frequencies(q0, q1)))

    # Qubit 1 is the lower frequency: it is the control.
    assert plan.selected_targets == ("1-0",)


def test_a_frequency_in_another_kind_of_unit_decides_nothing() -> None:
    state = frequencies({"value": 6.0, "unit": "GHz"}, {"value": 7.0, "unit": "ns"})

    plan = run_target_planner(QubexCRTargetPlanner(), two_qubit_request(state))

    assert plan.selected_targets == ()
    assert {e.reason for e in plan.excluded} == {
        "qubit 1 qubit_frequency is in 'ns', not a frequency unit"
    }


@pytest.mark.parametrize(
    ("fidelity", "reason"),
    [
        ({"value": 90.0, "unit": "%"}, "qubit 1 x90_gate_fidelity 0.9 is below 0.95"),
        (
            {"value": 0.99, "unit": "GHz"},
            "qubit 1 x90_gate_fidelity is in 'GHz', not a fraction or a percentage",
        ),
        (
            {"value": 1.5, "unit": "a.u."},
            "qubit 1 x90_gate_fidelity 1.5 a.u. is no fidelity in [0, 1]",
        ),
        ({"value": True}, "qubit 1 has no x90_gate_fidelity"),
        ({"value": float("nan")}, "qubit 1 has no x90_gate_fidelity"),
    ],
)
def test_a_fidelity_is_read_as_a_fraction(fidelity: Any, reason: str) -> None:
    state = frequencies({"value": 5.0}, {"value": 6.0})
    state["0"]["x90_gate_fidelity"] = {"value": 99.0, "unit": "%"}
    state["1"]["x90_gate_fidelity"] = fidelity

    plan = run_target_planner(
        QubexCRTargetPlanner(), two_qubit_request(state, min_1q_fidelity=0.95)
    )

    assert plan.selected_targets == ()
    assert {e.reason for e in plan.excluded} == {reason}


def test_a_percentage_fidelity_above_the_threshold_passes() -> None:
    state = frequencies({"value": 5.0}, {"value": 6.0})
    for qid in ("0", "1"):
        state[qid]["x90_gate_fidelity"] = {"value": 99.0, "unit": "%"}

    plan = run_target_planner(
        QubexCRTargetPlanner(), two_qubit_request(state, min_1q_fidelity=0.95)
    )

    assert plan.selected_targets == ("0-1",)


def test_malformed_couplings_are_left_out_and_the_rest_runs() -> None:
    listed = ("0-1", "0-0", "q1-q2", "0-00", "01-1", "0-1-2")

    plan = run_target_planner(
        QubexCRTargetPlanner(), two_qubit_request(frequencies(5.0, 6.0), targets=listed)
    )

    assert plan.selected_targets == ("0-1",)
    assert {e.target: e.reason for e in plan.excluded} == dict.fromkeys(
        listed[1:], "not a coupling of two distinct qubit IDs, such as '0-1'"
    )


@pytest.mark.parametrize(
    "planner", [QubexLocalSlotTargetPlanner(), QubexCheckerboardTargetPlanner()]
)
def test_malformed_qubits_are_left_out_and_the_rest_runs(planner: Any) -> None:
    request = TargetPlanRequest(
        CHIP,
        "one_qubit",
        candidate_targets=("0", "00", "q1", "01", "1"),
        candidate_qids=frozenset({"0", "1", "00", "q1", "01"}),
        qid_to_mux=QID_TO_MUX,
    )

    plan = run_target_planner(planner, request)

    assert set(plan.selected_targets) == {"0", "1"}
    assert {e.target for e in plan.excluded} == {"00", "q1", "01"}
    assert {e.reason for e in plan.excluded} == {"not a qubit ID, such as '0'"}


def test_coordinates_place_a_pair_only_when_they_place_both_qubits() -> None:
    # Qubit 0 alone has coordinates, which would put it in the high group; as in V1, the
    # pair takes the legacy layout instead, where 0 is low and 1 high.
    request = two_qubit_request({}, coordinates={"0": (0.0, 1.0)})

    plan = run_target_planner(QubexCRTargetPlanner(), request)

    assert infer_direction_from_design("0", "1", 8, {0: QubitPosition(row=0, col=1)})
    assert plan.metadata["direction_method"] == "design_based"
    assert plan.selected_targets == ("0-1",)
    # Both placed: the coordinates decide.
    both = two_qubit_request({}, coordinates={"0": (0.0, 1.0), "1": (0.0, 2.0)})
    assert run_target_planner(QubexCRTargetPlanner(), both).selected_targets == ("1-0",)


# --- Registration and imports -------------------------------------------------------------


def test_the_planners_stay_out_of_the_v1_scheduler_list() -> None:
    planners = {"qubex-cr", "qubex-local-slot", "qubex-checkerboard"}

    assert {scheduler.kind for scheduler in PLUGIN.schedulers} == {"target_planner"}
    assert not planners & set(available_scheduler_plugins())
    assert planners <= set(list_target_planners())


def test_the_backend_imports_the_planners_only_when_asked() -> None:
    # A module-level import would make the backend need a plugin SDK with target planning.
    tree = ast.parse(Path(adapter.__file__).read_text(encoding="utf-8"))

    top_level = {
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert not {name for name in top_level if name.startswith("qdash_qubex.schedulers")}
    assert isinstance(QubexBackend.default_target_planner("two_qubit"), QubexCRTargetPlanner)


# --- Exact unit scaling, older SDKs, and non-ASCII digits ---------------------------------


@pytest.mark.parametrize(
    ("q0", "q1"),
    [
        ({"value": 0.0051, "unit": "THz"}, {"value": 5.1, "unit": "GHz"}),
        ({"value": 5000.1, "unit": "MHz"}, {"value": 5.0001, "unit": "GHz"}),
        ({"value": 5000.2, "unit": "MHz"}, ParameterModel(value=5.0002, unit="GHz")),
    ],
)
def test_one_frequency_in_two_units_has_no_direction(q0: Any, q1: Any) -> None:
    plan = run_target_planner(QubexCRTargetPlanner(), two_qubit_request(frequencies(q0, q1)))

    assert plan.selected_targets == ()
    assert {e.reason for e in plan.excluded} == {
        "both qubits have the same measured qubit_frequency"
    }


def test_a_small_real_frequency_difference_still_decides() -> None:
    state = frequencies({"value": 5.0000001, "unit": "GHz"}, {"value": 5000.0, "unit": "MHz"})

    plan = run_target_planner(QubexCRTargetPlanner(), two_qubit_request(state))

    assert plan.selected_targets == ("1-0",)


def test_a_percentage_fidelity_at_the_threshold_passes() -> None:
    state = frequencies({"value": 5.0}, {"value": 6.0})
    for qid in ("0", "1"):
        state[qid]["x90_gate_fidelity"] = ParameterModel(value=95.02, unit="%")

    plan = run_target_planner(
        QubexCRTargetPlanner(), two_qubit_request(state, min_1q_fidelity=0.9502)
    )

    assert plan.selected_targets == ("0-1",)
    below = run_target_planner(
        QubexCRTargetPlanner(), two_qubit_request(state, min_1q_fidelity=0.95021)
    )
    assert {e.target: e.reason for e in below.excluded} == {
        "0-1": "qubit 0 x90_gate_fidelity 0.9502 is below 0.95021",
        "1-0": "qubit 1 x90_gate_fidelity 0.9502 is below 0.95021",
    }


@dataclass(frozen=True)
class SchedulerSpecWithoutKind:
    """``SchedulerSpec`` as plugin SDKs before target planning define it."""

    name: str
    target: str


def test_an_sdk_without_target_planning_loads_the_plugin_without_its_planners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(plugin_sdk, "SchedulerSpec", SchedulerSpecWithoutKind)
    try:
        older = importlib.reload(plugin_module)
        assert older.PLUGIN.schedulers == ()
        assert [backend.name for backend in older.PLUGIN.backends] == ["qubex"]
    finally:
        monkeypatch.undo()
        importlib.reload(plugin_module)
    assert {scheduler.name for scheduler in plugin_module.PLUGIN.schedulers} == {
        "qubex-cr",
        "qubex-local-slot",
        "qubex-checkerboard",
    }


@pytest.mark.parametrize(
    "planner", [QubexLocalSlotTargetPlanner(), QubexCheckerboardTargetPlanner()]
)
def test_a_non_ascii_digit_is_no_qubit_id(planner: Any) -> None:
    request = TargetPlanRequest(
        CHIP, "one_qubit", candidate_qids=frozenset({"0", "1", "²"}), qid_to_mux=QID_TO_MUX
    )

    plan = run_target_planner(planner, request)

    assert set(plan.selected_targets) == {"0", "1"}
    assert plan.excluded == (ExcludedTarget("²", "not a qubit ID, such as '0'"),)
