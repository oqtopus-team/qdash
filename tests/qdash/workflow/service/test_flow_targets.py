"""Per-run target overrides preserve code defaults unless explicitly requested."""

import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, MagicMock, patch

import pytest
from pydantic import ValidationError

from qdash.datamodel.calibration_spec import CalibrationSpec, CalibrationSpecTargets
from qdash.datamodel.flow_targets import TARGET_CONTEXT_KEY, FlowTargetOverride
from qdash.workflow.execution.settings import RuntimeSettings
from qdash.workflow.service.flow_targets import override_run, override_target, read_target_override

CR: dict[str, Any] = {"type": "TwoQubit", "tasks": [{"name": "CheckCrossResonance"}]}
SELECTED = FlowTargetOverride(coupling_pairs=[["63", "85"], ["85", "63"], ["64", "42"]])


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"mux_ids": []},
        {"mux_ids": [-1]},
        {"mux_ids": [True]},
        {"qids": ["a"]},
        {"qids": ["1", "1"]},
        {"qids": ["1"], "mux_ids": [0]},
        {"qids": ["1"], "exclude_qids": ["2"]},
        {"coupling_pairs": []},
        {"coupling_pairs": [["63"]]},
        {"coupling_pairs": [["63", "85", "1"]]},
        {"coupling_pairs": [["63", "63"]]},
        {"coupling_pairs": [["63", "x"]]},
        {"coupling_pairs": [["63", 85]]},
        {"coupling_pairs": [["63", "85"], ["63", "85"]]},
        {"coupling_pairs": [["63", "85"]], "qids": ["1"]},
        {"coupling_pairs": [["63", "85"]], "exclude_qids": ["2"]},
    ],
)
def test_invalid_overrides(value):
    with pytest.raises(ValidationError):
        FlowTargetOverride.model_validate(value)


def test_unchanged_targets_preserve_identity():
    target = CalibrationSpecTargets(mux_ids=[1], exclude_qids=["4"])
    assert override_target(target, None) is target


def test_mode_switch_replaces_original_exclusions():
    assert override_target(
        CalibrationSpecTargets(mux_ids=[1], exclude_qids=["4"]), FlowTargetOverride(qids=["9"])
    ) == CalibrationSpecTargets(qids=["9"])


def test_no_flow_context_leaves_defaults():
    assert read_target_override() is None


def test_context_override_replaces_the_pipeline_targets(monkeypatch):
    from qdash.workflow.service import runs

    override = FlowTargetOverride(qids=["9"])
    context = SimpleNamespace(
        flow_run=SimpleNamespace(context={TARGET_CONTEXT_KEY: override.model_dump()})
    )
    run_spec_steps = MagicMock()
    monkeypatch.setattr(
        "qdash.workflow.service.spec_runner.run_spec_steps",
        run_spec_steps,
    )
    settings = RuntimeSettings(
        username="user", chip_id="chip", project_id="project", backend_name="qubex_emulator"
    )
    spec = CalibrationSpec.model_validate(
        {"spec_version": 3, "targets": {"mux_ids": [0]}, "steps": [{"type": "BringUp"}]}
    )
    with patch.dict(
        sys.modules,
        {"prefect.context": SimpleNamespace(FlowRunContext=SimpleNamespace(get=lambda: context))},
    ):
        runs.run_spec_calibration_with_runtime(settings, spec)

    overridden = spec.model_copy(update={"targets": CalibrationSpecTargets(qids=["9"])})
    run_spec_steps.assert_called_once_with(ANY, overridden, approved_plan=None, options=None)
    # The caller's spec keeps its own targets.
    assert spec.targets == CalibrationSpecTargets(mux_ids=[0])


def test_workers_never_read_the_override():
    """Workers keep their scheduled subset: borrowing never consults the run context."""
    import inspect

    from qdash.workflow.service import runtime as session

    assert "read_target_override" not in inspect.getsource(session)


def test_directed_pairs_are_preserved_in_order():
    assert SELECTED.pairs() == [("63", "85"), ("85", "63"), ("64", "42")]
    assert SELECTED.mode == "coupling_pairs"


@pytest.mark.parametrize(
    "target", [CalibrationSpecTargets(mux_ids=[0]), CalibrationSpecTargets(qids=["0"])]
)
def test_coupling_override_requires_coupling_targets(target):
    with pytest.raises(ValueError, match="CouplingTargets"):
        override_target(target, SELECTED)


def test_qubit_override_rejects_coupling_targets():
    with pytest.raises(ValueError, match="MuxTargets or QubitTargets"):
        override_target(CalibrationSpecTargets(pairs=[("0", "1")]), FlowTargetOverride(qids=["1"]))


def _spec(steps: list[dict[str, Any]], pairs: list[list[str]] | None = None) -> CalibrationSpec:
    targets = {"pairs": pairs if pairs is not None else [["0", "1"]]}
    return CalibrationSpec.model_validate({"spec_version": 3, "targets": targets, "steps": steps})


def test_coupling_override_replaces_only_the_targets():
    """The selected pairs replace the targets; the spec's steps are left as they are."""
    pairs = [["0", "1"], ["4", "5"], ["2", "3"]]
    spec = _spec([{"type": "GenerateCRSchedule", "max_parallel_ops": 4}, CR], pairs)
    before = spec.model_dump()

    run = override_run(spec, SELECTED)

    assert run.targets.directed_pairs() == [("63", "85"), ("85", "63"), ("64", "42")]
    assert run.steps == spec.steps
    assert spec.model_dump() == before


def test_missing_override_preserves_the_spec():
    spec = _spec([CR])

    assert override_run(spec, None) is spec


@pytest.mark.parametrize(
    "step",
    [
        {"type": "GenerateCRSchedule"},
        {"type": "OneQubit", "tasks": [{"name": "CheckRabi"}]},
    ],
    ids=["schedule", "one_qubit"],
)
def test_coupling_override_needs_a_two_qubit_step(step):
    with pytest.raises(ValueError, match="a TwoQubit step"):
        override_run(_spec([step]), SELECTED)


@pytest.mark.parametrize(
    ("step", "name"),
    [
        ({**CR, "rounds": [[["0", "1"]]]}, "two_qubit"),
        (
            {
                "type": "OneQubit",
                "step_id": "by_hand",
                "tasks": [{"name": "CheckRabi"}],
                "rounds": [["0"], ["1"]],
            },
            "by_hand",
        ),
    ],
    ids=["two_qubit", "one_qubit"],
)
def test_an_override_rejects_manual_steps(step, name):
    with pytest.raises(ValueError, match=f"Manual steps: {name}"):
        override_run(_spec([step, CR | {"step_id": "cr"}]), SELECTED)


def test_invalid_overrides_stop_the_run_before_a_session_exists(monkeypatch):
    from qdash.workflow.service import runs

    context = SimpleNamespace(
        flow_run=SimpleNamespace(context={TARGET_CONTEXT_KEY: SELECTED.model_dump()})
    )
    created = MagicMock()
    monkeypatch.setattr(runs, "CalibrationRuntime", created)
    settings = RuntimeSettings(
        username="user", chip_id="chip", project_id="project", backend_name="qubex_emulator"
    )
    with (
        patch.dict(
            sys.modules,
            {
                "prefect.context": SimpleNamespace(
                    FlowRunContext=SimpleNamespace(get=lambda: context)
                )
            },
        ),
        pytest.raises(ValueError, match="CouplingTargets"),
    ):
        runs.run_spec_calibration_with_runtime(
            settings,
            CalibrationSpec.model_validate(
                {"spec_version": 3, "targets": {"qids": ["0", "1"]}, "steps": [CR]}
            ),
        )

    created.assert_not_called()


def test_selected_pairs_reach_the_pipeline_as_targets(monkeypatch):
    from qdash.workflow.service import runs

    context = SimpleNamespace(
        flow_run=SimpleNamespace(context={TARGET_CONTEXT_KEY: SELECTED.model_dump()})
    )
    run_spec_steps = MagicMock()
    monkeypatch.setattr(
        "qdash.workflow.service.spec_runner.run_spec_steps",
        run_spec_steps,
    )
    settings = RuntimeSettings(
        username="user", chip_id="chip", project_id="project", backend_name="qubex_emulator"
    )
    spec = _spec([CR])
    with patch.dict(
        sys.modules,
        {"prefect.context": SimpleNamespace(FlowRunContext=SimpleNamespace(get=lambda: context))},
    ):
        runs.run_spec_calibration_with_runtime(settings, spec)

    selected = _spec([CR], [["63", "85"], ["85", "63"], ["64", "42"]])
    run_spec_steps.assert_called_once_with(ANY, selected, approved_plan=None, options=None)
