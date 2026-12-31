from __future__ import annotations

import importlib

import pytest

from qdash.calibration import sweep
from qdash.datamodel.calibration_spec import step_calls
from qdash.workflow.service.targets import MuxTargets, QubitTargets
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import call_ids, effective_settings, names, settings

one_qubit_module = importlib.import_module("qdash_qubex.templates.one_qubit")


FakeSession = fake_session_class()


def test_one_qubit_template_uses_explicit_qids(monkeypatch) -> None:
    install_fake_session(monkeypatch, one_qubit_module, FakeSession)

    result = one_qubit_module.one_qubit(
        username="alice",
        chip_id="64Q",
        qids=["0", "1"],
    )

    assert isinstance(result["targets"], QubitTargets)
    assert result["targets"].qids == ["0", "1"]


def test_one_qubit_template_prefers_mux_ids(monkeypatch) -> None:
    install_fake_session(monkeypatch, one_qubit_module, FakeSession)

    result = one_qubit_module.one_qubit(
        username="alice",
        chip_id="64Q",
        mux_ids=[0],
        qids=["8"],
    )

    assert isinstance(result["targets"], MuxTargets)
    assert result["targets"].mux_ids == [0]


def test_one_qubit_template_requires_explicit_targets(monkeypatch) -> None:
    install_fake_session(monkeypatch, one_qubit_module, FakeSession)

    with pytest.raises(ValueError, match="mux_ids or qids is required"):
        one_qubit_module.one_qubit(username="alice", chip_id="64Q")


def test_one_qubit_template_passes_template_task_lists(monkeypatch) -> None:
    from qdash.datamodel.calibration_spec import FilterByStatusStep

    coarse_one_module = importlib.import_module("qdash_qubex.templates.coarse_one")
    fine_one_module = importlib.import_module("qdash_qubex.templates.fine_one")
    for module in (one_qubit_module, coarse_one_module, fine_one_module):
        install_fake_session(monkeypatch, module, FakeSession)

    result = one_qubit_module.one_qubit(username="alice", chip_id="64Q", mux_ids=[0])
    coarse_step = coarse_one_module.coarse_one(username="alice", chip_id="64Q", mux_ids=[0])[
        "steps"
    ][0]
    fine_step = fine_one_module.fine_one(username="alice", chip_id="64Q", mux_ids=[0])["steps"][0]

    steps = result["steps"]
    assert len(steps) == 3
    assert effective_settings(steps[0].tasks) == effective_settings(coarse_step.tasks)
    assert isinstance(steps[1], FilterByStatusStep)
    assert effective_settings(steps[2].tasks) == effective_settings(fine_step.tasks)
    assert "task_parameters" not in result["kwargs"]


PULSE_SETTINGS = {
    "CreateHPIPulse": {"hpi_duration": 32, "interval": 256 * 1024},
    "CreatePIPulse": {"pi_duration": 32, "interval": 256 * 1024},
    "CreateDRAGHPIPulse": {"drag_hpi_duration": 16, "interval": 384 * 1024},
    "CreateDRAGPIPulse": {"drag_pi_duration": 24, "interval": 384 * 1024},
}
BENCHMARK_SETTINGS = {
    "RandomizedBenchmarking": {"n_trials": 30, "shots": 1024, "interval": 512 * 1024},
    "X90InterleavedRandomizedBenchmarking": {"n_trials": 30, "shots": 1024, "interval": 512 * 1024},
}
MEASUREMENT_INTERVALS = {
    "CheckCoarseReadoutParams": 384 * 1024,
    "CheckDRAGHPIPulse": 384 * 1024,
    "CheckDRAGPIPulse": 384 * 1024,
    "CheckHPIPulse": 384 * 1024,
    "CheckOptimalReadoutAmplitude": 512 * 1024,
    "CheckOptimalReadoutFrequency": 512 * 1024,
    "CheckPIPulse": 384 * 1024,
    "CheckRabi": 256 * 1024,
}


@pytest.mark.parametrize("check_only", [False, True])
def test_one_qubit_template_sets_durations_on_every_pulse_call(monkeypatch, check_only) -> None:
    install_fake_session(monkeypatch, one_qubit_module, FakeSession)

    result = one_qubit_module.one_qubit(
        username="alice", chip_id="64Q", mux_ids=[0], check_only=check_only
    )

    expected_runs = (
        PULSE_SETTINGS
        | BENCHMARK_SETTINGS
        | {name: {"interval": interval} for name, interval in MEASUREMENT_INTERVALS.items()}
    )
    expected_runs["ReadoutClassification"] = {"shots": 16384, "interval": 512 * 1024}
    expected_settings = {name: settings(run=run) for name, run in expected_runs.items()}
    expected_settings["CheckAdaptiveRamsey"] = settings(
        run={
            "coarse_time_range": sweep.arange(0, 10_001, 100),
            "coarse_detuning": 0.001,
            "fine_time_range": sweep.arange(0, 50_001, 500),
            "fine_detuning": 0.0002,
            "interval": 384 * 1024,
        }
    )
    for name in ("CheckT1", "CheckT2Echo"):
        expected_settings[name] = settings(
            run={"interval": 384 * 1024, "time_range": sweep.logspace(2, 6, 41)}
        )
    pulse_calls = 0
    for step in result["steps"]:
        for call in getattr(step, "tasks", None) or ():
            expected = expected_settings.get(call.name, settings())
            assert call.effective_settings({}) == expected, call.resolved_call_id
            pulse_calls += call.name in PULSE_SETTINGS
    # Four pulse types in the coarse stage, plus three rounds of them in the fine stage.
    assert pulse_calls == (4 if check_only else 16)


@pytest.mark.parametrize("check_only", [False, True])
def test_one_qubit_template_check_calibrates_and_checks_all_pulses(monkeypatch, check_only) -> None:
    install_fake_session(monkeypatch, one_qubit_module, FakeSession)

    result = one_qubit_module.one_qubit(
        username="alice", chip_id="64Q", mux_ids=[0], check_only=check_only
    )

    assert len(result["steps"]) == (1 if check_only else 3)
    assert names(result["steps"][0].tasks) == [
        "Configure",
        "CheckCoarseReadoutParams",
        "Configure",
        "CheckRabi",
        "CheckRabi",
        "CreateHPIPulse",
        "CheckHPIPulse",
        "CreatePIPulse",
        "CheckPIPulse",
        "CreateDRAGHPIPulse",
        "CheckDRAGHPIPulse",
        "CreateDRAGPIPulse",
        "CheckDRAGPIPulse",
        "CheckT1",
        "CheckT2Echo",
        "CheckAdaptiveRamsey",
    ]


@pytest.mark.parametrize("use_mux", [False, True])
def test_fine_one_optimizes_readout_before_classification_in_fine_tune_stage(
    monkeypatch, use_mux
) -> None:
    from qdash.datamodel.calibration_spec import OneQubitStep

    fine_one_module = importlib.import_module("qdash_qubex.templates.fine_one")
    install_fake_session(monkeypatch, fine_one_module, FakeSession)
    install_fake_session(monkeypatch, one_qubit_module, FakeSession)
    result = fine_one_module.fine_one(
        username="alice",
        chip_id="64Q",
        qids=["8"],
        mux_ids=[0] if use_mux else None,
        exclude_qids=["2"],
        flow_name="fine-check",
        tags=["fine"],
        project_id="project-1",
    )

    if use_mux:
        assert isinstance(result["targets"], MuxTargets)
        assert result["targets"].mux_ids == [0]
        assert result["targets"].exclude_qids == ["2"]
    else:
        assert isinstance(result["targets"], QubitTargets)
        assert result["targets"].qids == ["8"]
    assert len(result["steps"]) == 1
    step = result["steps"][0]
    assert isinstance(step, OneQubitStep) and step.step_id == "one_qubit_fine_tune"
    assert step.execution_mode == "parallel_by_round"
    assert step.tasks is not None
    tasks = names(step.tasks)
    # Every repeated pulse calibration is its own call, named after its round.
    assert len(set(call_ids(step_calls(step)))) == len(step.tasks)
    assert tasks[0] == "Configure"
    optimization_indices = [
        i for i, name in enumerate(tasks) if name.startswith("CheckOptimalReadout")
    ]
    assert [tasks[i] for i in optimization_indices] == [
        "CheckOptimalReadoutAmplitude",
        "CheckOptimalReadoutFrequency",
        "CheckOptimalReadoutAmplitude",
        "CheckOptimalReadoutFrequency",
    ]
    for amplitude_index, frequency_index in zip(
        optimization_indices[::2], optimization_indices[1::2], strict=True
    ):
        assert frequency_index == amplitude_index + 1
        assert tasks[frequency_index + 1] == "Configure"
        # Refresh the base pulses and both DRAG pulses, with checks, before each pair.
        assert tasks[amplitude_index - 9 : amplitude_index] == [
            "CheckRabi",
            "CreateHPIPulse",
            "CheckHPIPulse",
            "CreatePIPulse",
            "CheckPIPulse",
            "CreateDRAGHPIPulse",
            "CheckDRAGHPIPulse",
            "CreateDRAGPIPulse",
            "CheckDRAGPIPulse",
        ]
    # Finish with the full pulse calibration at the final readout settings.
    omitted_tasks = {"CheckT1Average", "CheckT2EchoAverage", "Check1QGateCoherenceLimit"}
    assert omitted_tasks.isdisjoint(tasks)
    assert tasks[optimization_indices[-1] + 2 :] == [
        "CheckRabi",
        "CreateHPIPulse",
        "CheckHPIPulse",
        "CreatePIPulse",
        "CheckPIPulse",
        "CreateDRAGHPIPulse",
        "CheckDRAGHPIPulse",
        "CreateDRAGPIPulse",
        "CheckDRAGPIPulse",
        "ReadoutClassification",
        "RandomizedBenchmarking",
        "X90InterleavedRandomizedBenchmarking",
    ]
    full = one_qubit_module.one_qubit(username="alice", chip_id="64Q", qids=["8"])
    assert result["kwargs"]["default_run_parameters"] == full["kwargs"]["default_run_parameters"]
    assert "task_parameters" not in result["kwargs"]
    assert effective_settings(step.tasks) == effective_settings(full["steps"][2].tasks)
    # The run is named from the launch; the template does not pass flow_name on.
    assert result["kwargs"]["flow_name"] is None
    assert result["kwargs"]["project_id"] == "project-1"
    assert result["kwargs"]["tags"] == ["fine"]
    assert "skip_execution" not in result["kwargs"]


def test_fine_one_requires_explicit_targets(monkeypatch) -> None:
    fine_one_module = importlib.import_module("qdash_qubex.templates.fine_one")
    install_fake_session(monkeypatch, fine_one_module, FakeSession)
    with pytest.raises(ValueError, match="mux_ids or qids is required"):
        fine_one_module.fine_one(username="alice", chip_id="64Q")


def test_fine_one_names_every_call_after_its_round(monkeypatch) -> None:
    fine_one_module = importlib.import_module("qdash_qubex.templates.fine_one")
    install_fake_session(monkeypatch, fine_one_module, FakeSession)

    result = fine_one_module.fine_one(username="alice", chip_id="64Q", qids=["0"])

    def pulse_round(round_name: str) -> list[str]:
        return [
            f"rabi_{round_name}",
            f"hpi_create_{round_name}",
            f"hpi_check_{round_name}",
            f"pi_create_{round_name}",
            f"pi_check_{round_name}",
            f"drag_hpi_create_{round_name}",
            f"drag_hpi_check_{round_name}",
            f"drag_pi_create_{round_name}",
            f"drag_pi_check_{round_name}",
        ]

    assert call_ids(step_calls(result["steps"][0])) == [
        "configure_round1",
        *pulse_round("round1"),
        "readout_amplitude_round1",
        "readout_frequency_round1",
        "configure_round2",
        *pulse_round("round2"),
        "readout_amplitude_round2",
        "readout_frequency_round2",
        "configure_final",
        *pulse_round("final"),
        "ReadoutClassification",
        "RandomizedBenchmarking",
        "X90InterleavedRandomizedBenchmarking",
    ]


@pytest.mark.parametrize("check_only", [False, True])
def test_batch_runs_every_call_of_both_stages_natively_batched(monkeypatch, check_only) -> None:
    from qdash.calibration import OneQubit
    from qdash.workflow.planning.lowering import task_spec_from_base_task
    from qdash_qubex.tasks.registry import ALL_TASKS

    install_fake_session(monkeypatch, one_qubit_module, FakeSession)
    reference = one_qubit_module.one_qubit(
        username="alice", chip_id="64Q", mux_ids=[0], check_only=check_only
    )
    batched = one_qubit_module.one_qubit(
        username="alice", chip_id="64Q", mux_ids=[0], check_only=check_only, batch=True
    )

    tasks = {task.name: task for task in ALL_TASKS}
    plain = [d for d in reference["definitions"] if isinstance(d, OneQubit)]
    stages = [d for d in batched["definitions"] if isinstance(d, OneQubit)]
    assert len(stages) == (1 if check_only else 2)
    # Unbatched, the stages leave batching to the backend and keep their plan unchanged.
    assert all(stage.batch is None for stage in plain)
    for stage, expected in zip(stages, plain, strict=True):
        assert stage.batch is True
        assert stage.execution_mode == expected.execution_mode == "parallel_by_round"
        # Workflow Core V2 refuses batch=true for a task without batch execution or a call
        # that overrides inputs.
        for call in stage.tasks:
            assert task_spec_from_base_task(tasks[call.name]).fusable, call.name
            assert not call.input, call.resolved_call_id
    runtime = [step for step in batched["steps"] if hasattr(step, "tasks")]
    expected_runtime = [step for step in reference["steps"] if hasattr(step, "tasks")]
    assert [effective_settings(step.tasks) for step in runtime] == [
        effective_settings(step.tasks) for step in expected_runtime
    ]
