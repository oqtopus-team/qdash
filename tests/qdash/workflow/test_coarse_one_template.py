"""Verify coarse template targets, stage boundaries, and execution configuration."""

from __future__ import annotations

import importlib

import pytest

from qdash.datamodel.calibration_spec import OneQubitStep
from qdash.workflow.service.targets import MuxTargets, QubitTargets
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import effective_settings, names, settings

coarse_one_module = importlib.import_module("qdash_qubex.templates.coarse_one")


FakeSession = fake_session_class()


@pytest.fixture(autouse=True)
def fake_calibration_service(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_session(monkeypatch, coarse_one_module, FakeSession)


def test_coarse_one_configures_before_readout_search_and_calibrates_all_pulses() -> None:
    result = coarse_one_module.coarse_one(username="alice", chip_id="64Q", qids=["0"])

    assert len(result["steps"]) == 1
    step = result["steps"][0]
    assert isinstance(step, OneQubitStep) and step.step_id == "one_qubit_check"
    assert step.execution_mode == "parallel_by_round"
    assert names(step.tasks) == [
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


def test_coarse_one_uses_explicit_qubits() -> None:
    result = coarse_one_module.coarse_one(username="alice", chip_id="64Q", qids=["0", "1"])

    assert isinstance(result["targets"], QubitTargets)
    assert result["targets"].qids == ["0", "1"]


def test_coarse_one_prefers_mux_targets_and_preserves_exclusions() -> None:
    result = coarse_one_module.coarse_one(
        username="alice", chip_id="64Q", mux_ids=[0, 1], exclude_qids=["2"], qids=["8"]
    )

    assert isinstance(result["targets"], MuxTargets)
    assert result["targets"].mux_ids == [0, 1]
    assert result["targets"].exclude_qids == ["2"]


def test_coarse_one_requires_explicit_targets() -> None:
    with pytest.raises(ValueError, match="mux_ids or qids is required"):
        coarse_one_module.coarse_one(username="alice", chip_id="64Q")


def test_coarse_one_forwards_execution_context_and_preserves_task_scan_defaults() -> None:
    result = coarse_one_module.coarse_one(
        username="alice",
        chip_id="64Q",
        qids=["0"],
        project_id="project-1",
        flow_name="coarse-check",
        tags=["coarse"],
    )

    assert result["args"] == ("alice", "64Q")
    assert result["kwargs"] == {
        "project_id": "project-1",
        # The run is named from the launch; the template does not pass flow_name on.
        "flow_name": None,
        "tags": ["coarse"],
        "default_run_parameters": {
            "readout_duration": 1024,
            "interval": 256 * 1024,
        },
    }


def test_coarse_one_sets_pulse_durations_on_each_pulse_call() -> None:
    result = coarse_one_module.coarse_one(username="alice", chip_id="64Q", qids=["0"])

    durations = {
        call_id: call_settings["run"]
        for call_id, call_settings in effective_settings(result["steps"][0].tasks)
        if call_id.startswith("Create")
    }
    assert durations == {
        "CreateHPIPulse": settings(run={"hpi_duration": 32, "interval": 256 * 1024})["run"],
        "CreatePIPulse": settings(run={"pi_duration": 32, "interval": 256 * 1024})["run"],
        "CreateDRAGHPIPulse": settings(run={"drag_hpi_duration": 16, "interval": 384 * 1024})[
            "run"
        ],
        "CreateDRAGPIPulse": settings(run={"drag_pi_duration": 24, "interval": 384 * 1024})["run"],
    }
