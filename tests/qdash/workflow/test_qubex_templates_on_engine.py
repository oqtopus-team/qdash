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
from typing import TYPE_CHECKING, Any

import pytest

from qdash.plugin_sdk import TaskTypes, TopologyView
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.core import BatchPolicy, HardwareProfile, Scheduler, TargetId, TaskCall
from qdash.workflow.core.parameters import ParamStore
from qdash.workflow.core.scheduler import TERMINAL, OpOutcome
from qdash.workflow.execution.session import validate_plan
from qdash.workflow.planning.graph import (
    CalibrationSegment,
    PlanningContext,
    lower_calibration_spec,
)
from qdash.workflow.planning.lowering import plan_from_calls
from qdash.workflow.service.spec_conversion import spec_of_steps, validated_steps
from qdash_qubex.backend import QubexBackend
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
        qid_to_mux={qid: int(qid) // 4 for qid in QUBITS},
        calibration_state=state,
        backend=QubexBackend,
    )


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


def _plans(
    monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict[str, Any]
) -> list[CalibrationPlan]:
    """The plan of every calibration segment of template ``name``, each validated."""
    module = importlib.import_module(f"qdash_qubex.templates.{name}")
    install_fake_session(monkeypatch, module, fake_session_class())
    result = getattr(module, name)(username="alice", chip_id="chip", **kwargs)
    spec = spec_of_steps(result["definition_targets"], validated_steps(result["definitions"]))
    registry = dict(backend_tasks("qubex"))
    segments = lower_calibration_spec(
        spec,
        step_targets={},
        task_registry=registry,
        backend=QubexBackend({}),
        planning=_planning(),
    )
    plans = [segment.plan for segment in segments if isinstance(segment, CalibrationSegment)]
    for plan in plans:
        validate_plan(plan, registry)
    return plans


def _lowered(monkeypatch: pytest.MonkeyPatch, name: str, kwargs: dict[str, Any]) -> list[TaskRun]:
    """The ops of every calibration segment of template ``name``."""
    return [op for plan in _plans(monkeypatch, name, kwargs) for op in plan.ops if op.sites]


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
        store.commit(key, 1.0, at=0.0, source_op_id="database")
    return store


def _run_declared(plans: Iterable[CalibrationPlan], store: ParamStore) -> dict[str, str]:
    """Run ``plans`` one after another on ``store``, each op publishing a value never seen
    before for every output it declares; what holds each op that did not succeed."""
    now = 0.0
    held: dict[str, str] = {}
    for plan in plans:
        engine = Scheduler(line_device(16, mux_size=1), HardwareProfile("declared"), store=store)
        engine.submit(plan.ops, now, gates=plan.gates)
        while batches := engine.dispatch(BatchPolicy(), now):
            for batch in batches:
                now += 1.0
                outcomes = {
                    op.op_id: OpOutcome(
                        "succeeded",
                        published=dict.fromkeys(op.writes, now),
                        outputs={name: now for name, _ in op.output_writes},
                    )
                    for op in batch.ops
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
    plans = _plans(monkeypatch, name, {"mux_ids": MUXES})

    assert _run_declared(plans, _stored(plans) if calibrated else ParamStore()) == {}


def _declared_plan(*names: str) -> CalibrationPlan:
    calls = [TaskCall(name) for name in names]
    return plan_from_calls(["0"], calls, dict(backend_tasks("qubex")), step_id="s")


def test_a_ramsey_keeps_the_pulse_calibrated_at_the_frequency_it_refines() -> None:
    plan = _declared_plan("CreateHPIPulse", "CheckRamsey", "CheckT2Echo")
    store = _stored([plan])

    assert _run_declared([plan], store) == {}
    pulse, frequency = store.current(("0", "hpi_amplitude")), ("0", "control_frequency")
    assert pulse is not None and pulse.source_op_id == "s:CreateHPIPulse@0"
    # The Ramsey moved it on since; the pulse still says what it was measured at.
    assert (pulse.dependency_versions[frequency], store.version(frequency)) == (1, 2)


def test_a_new_readout_point_still_voids_the_pulse_measured_at_the_old_one() -> None:
    plan = _declared_plan("CreateHPIPulse", "CheckOptimalReadoutAmplitude", "CheckHPIPulse")

    held = _run_declared([plan], _stored([plan]))

    assert list(held) == ["s:CheckHPIPulse@0"]
    assert "hpi_amplitude@0 (by s:CheckOptimalReadoutAmplitude@0)" in held["s:CheckHPIPulse@0"]
