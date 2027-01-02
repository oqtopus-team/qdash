"""Every Qubex flow template lowers and validates on Workflow Core V2 with the real tasks.

Each template builds its steps as a launch does; they are converted into the calibration
spec ``CalibrationSession.run`` runs, planned on a 16-qubit chip and lowered against the
Qubex backend's own task registry, and every segment's plan passes the checks a run makes
before anything reaches the hardware. Calibration publication stays on: a coupling task
publishes every output on its coupling, where V1's ``ResultSaver`` stores it.

The single-qubit templates also run to their end on the scheduler alone, every op publishing a
new value for each output it declares: no calibration a template makes may leave a later op of
it waiting for an input nothing calibrates again.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.services.calibration_session.workflow_overview import build_workflow_overview
from qdash.api.services.flow.plan_preview import build_execution_plan
from qdash.common.mux_mapping import MuxMapping
from qdash.common.scheduling_policies import BUILTIN_SCHEDULING_POLICIES
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import TaskTypes, TopologyView
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.core import HardwareProfile, Scheduler, TargetId, TaskCall
from qdash.workflow.core.parameters import ParamStore
from qdash.workflow.core.scheduler import TERMINAL, OpOutcome
from qdash.workflow.execution.session import validate_plan
from qdash.workflow.planning.graph import (
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
)
from qdash.workflow.planning.lowering import plan_from_calls
from qdash.workflow.planning.registry import resolve_scheduling_policy
from qdash.workflow.service.spec_conversion import spec_of_steps, validated_steps
from qdash_qubex.backend import QubexBackend
from qdash_qubex.manifest import FLOW_TEMPLATES_DIR
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.core.helpers import line_device

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.workflow.core import CalibrationPlan, TaskRun

QUBITS = [str(qid) for qid in range(16)]
MUXES = [0, 1, 2, 3]


def _lattice() -> TopologyView:
    """A 4x4 lattice, each coupling in both directions."""
    edges = []
    for qid in range(16):
        row, col = divmod(qid, 4)
        if col < 3:
            edges.append((str(qid), str(qid + 1)))
        if row < 3:
            edges.append((str(qid), str(qid + 4)))
    return TopologyView(
        qubits=tuple(QUBITS),
        couplings=tuple(pair for a, b in edges for pair in ((a, b), (b, a))),
    )


def _planning() -> PlanningContext:
    # No two lattice neighbours share a frequency, so every coupling has a direction.
    state = {
        qid: {
            "qubit_frequency": {"value": 7.0 + (int(qid) * 37 % 11) / 10, "unit": "GHz"},
            "x90_gate_fidelity": {"value": 0.99, "unit": ""},
        }
        for qid in QUBITS
    }
    return PlanningContext(
        chip_id="chip",
        candidate_qids=frozenset(QUBITS),
        topology=_lattice(),
        qid_to_mux=MuxMapping.legacy().muxes_of(QUBITS),
        mux_representatives=MuxMapping.legacy().representatives_of(QUBITS),
        calibration_state=state,
        backend=QubexBackend,
    )


FUNCTIONS = {"simple": "simple_calibration"}
"""The flow function of each template whose name differs from its module's."""

TEMPLATES: list[tuple[str, dict[str, Any]]] = [
    ("one_qubit", {"mux_ids": MUXES}),
    ("one_qubit", {"mux_ids": MUXES, "batch": True}),
    ("full_calibration", {"mux_ids": MUXES}),
    ("fast_full_calibration", {"mux_ids": MUXES}),
    ("two_qubit", {"qids": QUBITS}),
    ("two_qubit", {"qids": QUBITS, "inverse": True}),
    ("characterization", {"mux_ids": MUXES}),
    ("coherence_limit", {"mux_ids": MUXES}),
]


def _segments(
    monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict[str, Any]
) -> list[CalibrationSegment]:
    """Every calibration segment of template ``name``, each plan validated."""
    module = importlib.import_module(f"qdash_qubex.templates.{name}")
    install_fake_session(monkeypatch, module, fake_session_class())
    result = getattr(module, FUNCTIONS.get(name, name))(username="alice", chip_id="chip", **kwargs)
    spec = spec_of_steps(result["definition_targets"], validated_steps(result["definitions"]))
    registry = dict(backend_tasks("qubex"))
    segments = lower_calibration_spec(
        spec,
        step_targets={},
        task_registry=registry,
        backend=QubexBackend({}),
        planning=_planning(),
    )
    calibrations = [segment for segment in segments if isinstance(segment, CalibrationSegment)]
    for segment in calibrations:
        validate_plan(segment.plan, registry)
    return calibrations


def _lowered(monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict[str, Any]) -> list[TaskRun]:
    """The ops of every calibration segment of template ``name``."""
    return [op for s in _segments(monkeypatch, name, kwargs) for op in s.plan.ops if op.sites]


def _case_id(name: str, kwargs: dict[str, Any]) -> str:
    options = sorted(set(kwargs) - {"mux_ids", "qids"})
    return "-".join([name, *options])


@pytest.mark.parametrize(
    ("name", "kwargs"), TEMPLATES, ids=[_case_id(name, kw) for name, kw in TEMPLATES]
)
def test_the_template_lowers_and_validates_with_the_qubex_tasks(
    monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict[str, Any]
) -> None:
    ops = _lowered(monkeypatch, name, kwargs)

    assert ops
    registry = dict(backend_tasks("qubex"))
    couplings = [op for op in ops if registry[op.task_name].task_type == TaskTypes.COUPLING]
    for op in couplings:
        # Every coupling task publishes, and only on its own coupling.
        [site] = op.sites
        assert TargetId(site).kind == "coupling"
        assert {key_site for key_site, _ in op.writes} <= {site}
    if name in ("full_calibration", "fast_full_calibration", "two_qubit"):
        published = {op.task_name for op in couplings if op.update_params and op.writes}
        assert {"CheckCrossResonance", "CreateZX90"} <= published


def test_the_cross_resonance_outputs_are_stored_on_the_coupling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ops = _lowered(monkeypatch, "two_qubit", {"qids": QUBITS})

    cross_resonance = next(op for op in ops if op.task_name == "CheckCrossResonance")
    [site] = cross_resonance.sites
    names = {name for _, name in cross_resonance.writes}
    # Outputs declared with qid_role "control" or "target" too.
    assert {"cr_amplitude", "cancel_amplitude", "cr_duration"} <= names
    assert {key_site for key_site, _ in cross_resonance.writes} == {site}


def _stored(plans: Iterable[CalibrationPlan]) -> ParamStore:
    """A store holding a value from the database for every input of ``plans``."""
    store = ParamStore()
    for key in {key for plan in plans for op in plan.ops for key in op.reads}:
        store.commit(key, 1.0, at=0.0)
    return store


def _run_declared(
    plans: Iterable[tuple[CalibrationPlan, str]], store: ParamStore
) -> dict[str, str]:
    """Run ``plans``, each on the policy it names, one after another on ``store``, each op publishing a value never seen
    before for every output it declares; what holds each op that did not succeed."""
    now = 0.0
    held: dict[str, str] = {}
    for plan, policy_name in plans:
        policy = resolve_scheduling_policy(policy_name)
        engine = Scheduler(line_device(16, mux_size=1), HardwareProfile("declared"), store=store)
        engine.submit(plan.ops, now, gates=plan.gates)
        while batches := engine.dispatch(policy, now):
            for batch in batches:
                now += 1.0
                outcomes = {
                    op.op_id: OpOutcome(
                        "succeeded",
                        published=dict.fromkeys(op.writes, now),
                        outputs={name: now for name, _ in op.output_writes},
                    )
                    for op in batch.every_op
                }
                engine.complete_batch(batch.batch_id, outcomes, now)
        for op in engine.ops():
            if engine.status(op.op_id) not in TERMINAL:
                held[op.op_id] = engine.unfinished_reason(op.op_id)
            elif engine.status(op.op_id) != "succeeded":
                held[op.op_id] = engine.failure_reason(op.op_id)
    return held


@pytest.mark.parametrize("calibrated", [True, False], ids=["calibrated-before", "blank-chip"])
@pytest.mark.parametrize(
    "name",
    [
        "one_qubit",
        "fine_one",
        "full_calibration",
        "fast_full_calibration",
        "characterization",
        "coarse_one",
        "qubit_health_check",
    ],
)
def test_no_calibration_of_a_template_leaves_a_later_op_unfinished(
    monkeypatch: pytest.MonkeyPatch, name: str, calibrated: bool
) -> None:
    segments = _segments(monkeypatch, name, {"mux_ids": MUXES})

    assert _unfinished(segments, calibrated=calibrated) == {}


def _unfinished(segments: list[CalibrationSegment], *, calibrated: bool = True) -> dict[str, str]:
    """What holds each op of ``segments`` that did not run, each segment on its own policy."""
    plans = [(segment.plan, segment.scheduling_policy) for segment in segments]
    store = _stored(plan for plan, _ in plans) if calibrated else ParamStore()
    return _run_declared(plans, store)


@pytest.mark.parametrize("policy", [None, *BUILTIN_SCHEDULING_POLICIES])
@pytest.mark.parametrize(
    "name",
    ["bringup", "bringupv2", "box_setup", "check_waveform", "simple", "coherence_limit"],
)
def test_a_template_that_takes_a_policy_finishes_every_op_under_each(
    monkeypatch: pytest.MonkeyPatch, name: str, policy: str | None
) -> None:
    given = {} if policy is None else {"scheduling_policy": policy}

    segments = _segments(monkeypatch, name, {"mux_ids": MUXES, **given})

    # The policy is the one-qubit steps'; the couplings of coherence_limit are planned after them.
    assert segments[0].scheduling_policy == (policy or "mux_first")
    assert _unfinished(segments) == {}


@pytest.mark.parametrize(
    "name",
    [*FUNCTIONS, "one_qubit", "fine_one", "coarse_one", "ef_calibration", "coherence_check",
     "characterization", "qubit_health_check", "full_calibration", "fast_full_calibration",
     "bringup", "bringupv2", "box_setup", "check_waveform", "coherence_limit"],
)  # fmt: skip
def test_no_template_waits_at_a_policy_boundary_by_default(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    segments = _segments(monkeypatch, name, {"mux_ids": MUXES})

    assert segments
    assert "policy" not in {segment.boundary for segment in segments}


@pytest.mark.parametrize("before", [(), ("GenerateCRSchedule",)], ids=["planned", "scheduled"])
def test_the_api_places_the_boundary_of_the_default_planner_where_the_engine_does(
    before: tuple[str, ...],
) -> None:
    """The step names no planner: the API knows Qubex's from the manifest, the engine from
    the backend."""
    steps = [
        *({"type": kind} for kind in before),
        {"type": "OneQubit", "step_id": "rabi", "tasks": [{"name": "CheckRabi"}]},
        {"type": "TwoQubit", "step_id": "cr", "tasks": [{"name": "CheckCrossResonance"}]},
    ]
    spec = CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": {"qids": QUBITS}, "steps": steps}
    )
    source = [
        *(f"{kind}()" for kind in before),
        'OneQubit(step_id="rabi", tasks=[TaskCall(name="CheckRabi")])',
        'TwoQubit(step_id="cr", tasks=[TaskCall(name="CheckCrossResonance")])',
    ]

    segments = lower_calibration_spec(
        spec,
        # What the CR schedule's barrier plans at run time.
        step_targets={"cr": ["0-1"]} if before else {},
        task_registry=dict(backend_tasks("qubex")),
        backend=QubexBackend({}),
        planning=_planning(),
    )
    plan = build_execution_plan(
        flow_name="f",
        chip_id="chip",
        updated_at=datetime(2026, 11, 1, tzinfo=UTC),
        code=(
            "def f(username, chip_id):\n"
            '    context = resolve_calib_context(username, chip_id, backend="qubex")\n'
            "    session = CalibrationSession.from_context(context)\n"
            f"    session.run(QubitTargets({QUBITS!r}), steps=[{', '.join(source)}])\n"
        ),
        function_name="f",
        parameters={},
        chip_model=lambda: pytest.fail("no step has manual rounds"),
    )
    overview = build_workflow_overview(spec.model_dump(mode="json"), [], {}, backend_name="qubex")

    assert plan.status == "resolved", plan.reason
    assert overview is not None
    engine = [s.boundary for s in segments if isinstance(s, CalibrationSegment)]
    assert engine == ([None] if before else [None, "planning"])
    shown = [s.boundary for s in overview.segments if s.kind == "calibration"]
    assert shown == engine
    assert [step.boundary for step in plan.runs[0].steps if step.scope != "none"] == [
        None,
        engine[-1],
    ]


# The other templates build their steps at run time, so no preview shows them.
PREVIEWED = [
    (name, kwargs)
    for name, kwargs in TEMPLATES
    if name in {"full_calibration", "fast_full_calibration", "two_qubit", "coherence_limit"}
]


@pytest.mark.parametrize(
    ("name", "kwargs"), PREVIEWED, ids=[_case_id(name, kw) for name, kw in PREVIEWED]
)
def test_the_preview_tells_the_boundaries_the_engine_makes(
    monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict[str, Any]
) -> None:
    """Among them those of Qubex's default two-qubit planner, which no step names."""
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    function = FUNCTIONS.get(name, name)
    plan = build_execution_plan(
        flow_name=name,
        chip_id="chip",
        updated_at=datetime(2026, 11, 1, tzinfo=UTC),
        code=(FLOW_TEMPLATES_DIR / f"{name}.py").read_text(encoding="utf-8"),
        function_name=function,
        parameters=kwargs,
        chip_model=lambda: pytest.fail("no template step has manual rounds"),
    )
    assert plan.status == "resolved", plan.reason

    segments = _segments(monkeypatch, name, kwargs)

    previewed = [(s.name, s.boundary) for run in plan.runs for s in run.steps if s.boundary]
    made = [(s.steps[0].key, s.boundary) for s in segments if s.boundary]
    assert previewed == made


def _declared_plan(*names: str) -> CalibrationPlan:
    calls = [TaskCall(name) for name in names]
    return plan_from_calls(["0"], calls, dict(backend_tasks("qubex")), step_id="s")


def test_a_ramsey_keeps_the_pulse_calibrated_at_the_frequency_it_refines() -> None:
    plan = _declared_plan("CreateHPIPulse", "CheckRamsey", "CheckT2Echo")
    store = _stored([plan])

    assert _run_declared([(plan, "wavefront")], store) == {}
    pulse, frequency = store.current(("0", "hpi_amplitude")), ("0", "control_frequency")
    assert pulse is not None
    assert (pulse.version, pulse.invalidated_by) == (2, None)
    # The Ramsey moved it on since; the pulse is still linked to what it was measured at.
    assert (store.ancestry(("0", "hpi_amplitude"))[frequency], store.version(frequency)) == (1, 2)
