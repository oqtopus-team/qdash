"""Verify the targets, scheduling mode and tasks of the Qubex Emulator Calibration template."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from qdash.api.services.flow.target_defaults import (
    flow_parameter_names,
    resolve_target_defaults,
)
from qdash.calibration import sweep
from qdash.datamodel.flow_targets import FlowTargetOverride
from qdash.datamodel.task_call import TaskCall
from qdash.workflow.service._internal.flow_targets import override_target
from qdash.workflow.service.targets import MuxTargets, QubitTargets
from tests.qdash.workflow.calibration_session_fake import FakeContext, install_fake_session
from tests.qdash.workflow.task_call_helpers import effective_settings, names, settings

emulator_template = importlib.import_module("qdash_qubex_emulator.templates.qubex_emulator")


@pytest.fixture(autouse=True)
def recording_calib_service(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_session(monkeypatch, emulator_template)


def test_the_backend_choice_is_part_of_the_resolved_context() -> None:
    result = emulator_template.qubex_emulator_calibration(
        username="alice", chip_id="emu-16q", backend_name="qubex_emulator", project_id="p"
    )

    assert result["context"] == FakeContext("alice", "emu-16q", "p", "qubex_emulator")


def test_defaults_to_every_mux_scheduled_like_hardware() -> None:
    result = emulator_template.qubex_emulator_calibration(username="alice", chip_id="emu-16q")

    targets = result["targets"]
    assert isinstance(targets, MuxTargets)
    assert targets.mux_ids == list(range(4)) == emulator_template.MUX_IDS
    assert targets.exclude_qids == []
    [step] = result["steps"]
    assert names(step.tasks) == names(emulator_template.QUBEX_EMULATOR_CALIBRATION_TASKS)
    calls = dict(effective_settings(step.tasks))
    expected = settings(run={"time_range": sweep.logspace(2, 6, 41)})
    assert calls["CheckT1"] == expected
    assert calls["CheckT2Echo"] == expected
    assert calls["CheckRamsey"] == settings(run={"interval": 384 * 1024})
    # The hardware templates (bringup, check_waveform) default to the box-aware scheduler.
    assert step.execution_mode == "parallel_by_mux"


def test_mux_subset_exclusions_and_tasks_narrow_the_run() -> None:
    result = emulator_template.qubex_emulator_calibration(
        username="alice",
        chip_id="emu-16q",
        mux_ids=[1, 3],
        exclude_qids=["13"],
        tasks=[TaskCall(name="CheckRabi")],
        execution_mode="sequential",
    )

    targets = result["targets"]
    assert targets.mux_ids == [1, 3]
    assert targets.exclude_qids == ["13"]
    assert names(result["steps"][0].tasks) == ["CheckRabi"]
    assert result["steps"][0].execution_mode == "sequential"


def test_qids_select_qubits_when_no_mux_ids_are_given() -> None:
    result = emulator_template.qubex_emulator_calibration(
        username="alice", chip_id="emu-16q", qids=["0", "1"]
    )

    assert result["targets"] == QubitTargets(qids=["0", "1"])


def test_mux_ids_take_precedence_over_qids() -> None:
    result = emulator_template.qubex_emulator_calibration(
        username="alice", chip_id="emu-16q", mux_ids=[3], qids=["0", "1"]
    )

    assert result["targets"] == MuxTargets(mux_ids=[3], exclude_qids=[])


def test_execution_dialog_reads_the_template_default_targets() -> None:
    assert emulator_template.__file__ is not None
    source = Path(emulator_template.__file__).read_text()

    defaults = resolve_target_defaults(source, "qubex_emulator_calibration", {})

    assert defaults == FlowTargetOverride(mux_ids=list(range(4)))


@pytest.mark.parametrize(
    "override",
    [
        FlowTargetOverride(mux_ids=[1, 3], exclude_qids=["13"]),
        FlowTargetOverride(qids=["0", "5"]),
    ],
)
def test_template_targets_match_an_execution_override(override: FlowTargetOverride) -> None:
    # FlowService passes the override fields the entrypoint accepts as parameters, and
    # CalibrationSession.run replaces the targets from the run context. Both must agree so the
    # logged and executed targets are the same.
    assert emulator_template.__file__ is not None
    source = Path(emulator_template.__file__).read_text()
    accepted = flow_parameter_names(source, "qubex_emulator_calibration")
    parameters = {key: value for key, value in override.model_dump().items() if key in accepted}

    result = emulator_template.qubex_emulator_calibration(
        username="alice", chip_id="emu-16q", **parameters
    )

    assert result["targets"] == override_target(result["targets"], override)
