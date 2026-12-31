"""Verify the EF calibration template task order and execution settings."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.datamodel.calibration_spec import OneQubitStep, step_name
from qdash.workflow.service.targets import MuxTargets, QubitTargets
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import effective_settings, names, settings

if TYPE_CHECKING:
    from qdash_qubex.templates.ef_calibration import ConfigurationMode

ef_calibration_module = importlib.import_module("qdash_qubex.templates.ef_calibration")


FakeSession = fake_session_class()


@pytest.fixture(autouse=True)
def fake_calibration_service(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_session(monkeypatch, ef_calibration_module, FakeSession)


def test_ef_calibration_runs_expected_tasks_in_one_synchronized_step() -> None:
    result = ef_calibration_module.ef_calibration(
        username="alice",
        chip_id="64Q",
        qids=["0"],
    )

    assert len(result["steps"]) == 1
    step = result["steps"][0]
    assert isinstance(step, OneQubitStep)
    assert step_name(step) == "ef_calibration"
    assert step.execution_mode == "parallel_by_round"
    assert names(step.tasks) == [
        "ConfigureEF",
        "CheckRabi",
        "CreateHPIPulse",
        "CheckAdaptiveEFChevron",
        "CheckEFRabi",
        "CreateEFHPIPulse",
        "CreateEFPIPulse",
        "EFReadoutClassification",
    ]


def test_ef_calibration_forwards_context_and_shared_defaults() -> None:
    result = ef_calibration_module.ef_calibration(
        username="alice",
        chip_id="64Q",
        qids=["0"],
        configuration_mode="ge-ef-fh",
        tags=["ef"],
        flow_name="ef-check",
        project_id="project-1",
    )

    assert result["kwargs"] == {
        # The run is named from the launch; the template does not pass flow_name on.
        "flow_name": None,
        "tags": ["ef"],
        "project_id": "project-1",
        "default_run_parameters": {
            "readout_duration": 1024,
            "interval": 256 * 1024,
        },
    }


@pytest.mark.parametrize("configuration_mode", ["ge-ef-cr", "ge-ef-fh"])
def test_ef_calibration_calls_carry_their_settings(configuration_mode: ConfigurationMode) -> None:
    result = ef_calibration_module.ef_calibration(
        username="alice",
        chip_id="64Q",
        qids=["0"],
        configuration_mode=configuration_mode,
    )

    assert effective_settings(result["steps"][0].tasks) == [
        ("ConfigureEF", settings(run={"configuration_mode": configuration_mode})),
        ("CheckRabi", settings(run={"interval": 256 * 1024})),
        ("CreateHPIPulse", settings(run={"hpi_duration": 32, "interval": 256 * 1024})),
        ("CheckAdaptiveEFChevron", settings(run={"shots": 256, "interval": 256 * 1024})),
        ("CheckEFRabi", settings(run={"interval": 256 * 1024})),
        ("CreateEFHPIPulse", settings(run={"ef_hpi_duration": 32, "interval": 384 * 1024})),
        ("CreateEFPIPulse", settings(run={"ef_pi_duration": 32, "interval": 384 * 1024})),
        ("EFReadoutClassification", settings(run={"interval": 512 * 1024})),
    ]


def test_ef_calibration_builds_configuration_mode_per_run() -> None:
    fh = ef_calibration_module.ef_calibration(
        username="alice", chip_id="64Q", qids=["0"], configuration_mode="ge-ef-fh"
    )
    default = ef_calibration_module.ef_calibration(username="alice", chip_id="64Q", qids=["0"])

    # A later run with another mode does not change an earlier run's calls.
    assert fh["steps"][0].tasks[0].run == {"configuration_mode": {"value": "ge-ef-fh"}}
    assert default["steps"][0].tasks[0].run == {"configuration_mode": {"value": "ge-ef-cr"}}
    assert fh["steps"][0].tasks is not default["steps"][0].tasks


def test_ef_calibration_uses_explicit_qubits() -> None:
    result = ef_calibration_module.ef_calibration(username="alice", chip_id="64Q", qids=["0", "1"])

    assert isinstance(result["targets"], QubitTargets)
    assert result["targets"].qids == ["0", "1"]


def test_ef_calibration_prefers_mux_targets_and_preserves_exclusions() -> None:
    result = ef_calibration_module.ef_calibration(
        username="alice",
        chip_id="64Q",
        mux_ids=[0, 1],
        exclude_qids=["2"],
        qids=["8"],
    )

    assert isinstance(result["targets"], MuxTargets)
    assert result["targets"].mux_ids == [0, 1]
    assert result["targets"].exclude_qids == ["2"]


def test_ef_calibration_requires_explicit_targets() -> None:
    with pytest.raises(ValueError, match="mux_ids or qids is required"):
        ef_calibration_module.ef_calibration(username="alice", chip_id="64Q")


def test_ef_calibration_is_listed_as_a_template() -> None:
    module_file = ef_calibration_module.__file__
    assert module_file is not None
    metadata_path = Path(module_file).with_name("templates.json")
    templates = json.loads(metadata_path.read_text())

    assert any(
        template["id"] == "ef_calibration"
        and template["filename"] == "ef_calibration.py"
        and template["function_name"] == "ef_calibration"
        for template in templates
    )
