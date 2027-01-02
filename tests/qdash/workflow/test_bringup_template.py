from __future__ import annotations

import importlib

import pytest

from qdash.datamodel.calibration_spec import step_name
from qdash_qubex.tasks import CheckAdaptiveChevron
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import effective_settings, names, settings

bringup_module = importlib.import_module("qdash_qubex.templates.bringup")


FakeSession = fake_session_class()


def test_bringup_configures_muxes_before_measurements(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringup_module, FakeSession)

    result = bringup_module.bringup(
        username="alice",
        chip_id="16Q-test",
        mux_ids=[0],
    )

    assert [step_name(step) for step in result["steps"]] == ["configure_all", "bringup"]


def test_bringup_step_accepts_resonator_assignment_order() -> None:
    from qdash.datamodel.task_call import TaskCall
    from qdash.workflow.service.barriers import BringUp

    step = BringUp(execution_mode="parallel_batch", resonator_assignment_order=[0, 3, 1, 2])

    resonator = [call for call in step.calls() if call.name == "CheckResonatorSpectroscopy"]
    assert resonator
    assert all(
        call.settings()["run"]["resonator_assignment_order"] == {"value": [0, 3, 1, 2]}
        for call in resonator
    )
    assert all(
        "resonator_assignment_order" not in (call.run or {})
        for call in step.calls()
        if call.name != "CheckResonatorSpectroscopy"
    )
    # A call's own order takes precedence over the step's.
    own = BringUp(
        execution_mode="parallel_batch",
        tasks=[
            TaskCall(name="CheckResonatorSpectroscopy", run={"resonator_assignment_order": [1]})
        ],
        resonator_assignment_order=[0, 3, 1, 2],
    )
    assert own.calls()[0].settings()["run"]["resonator_assignment_order"] == {"value": [1]}


def test_bringup_template_passes_template_task_list(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringup_module, FakeSession)

    result = bringup_module.bringup(username="alice", chip_id="16Q-test", mux_ids=[0])

    assert names(result["steps"][1].tasks) == names(bringup_module.BRINGUP_TASKS)


def test_bringup_template_preserves_task_specific_acquisition_settings(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringup_module, FakeSession)

    result = bringup_module.bringup(username="alice", chip_id="16Q-test", mux_ids=[0])

    assert FakeSession.last_kwargs is not None
    assert "task_parameters" not in FakeSession.last_kwargs
    assert FakeSession.last_kwargs["default_run_parameters"] == {
        "readout_duration": 1024,
        "interval": 150 * 1024,
    }
    # Call settings take precedence over the shared interval default.
    assert effective_settings(result["steps"][1].tasks) == [
        ("CheckResonatorSpectroscopy", settings(run={"shots": 1024, "interval": 256})),
        ("CheckQubitSpectroscopy", settings(run={"shots": 1024, "interval": 1024})),
        ("CheckControlAmplitude", settings(run={"shots": 8192})),
        ("CheckAdaptiveChevron", settings(run={"shots": 256})),
    ]
    adaptive = result["steps"][1].tasks[-1]
    assert adaptive.run is not None
    assert adaptive.run["shots"]["value"] == CheckAdaptiveChevron.run_spec["shots"].default


def test_bringup_template_requires_explicit_mux_ids(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringup_module, FakeSession)

    with pytest.raises(ValueError, match="mux_ids is required"):
        bringup_module.bringup(username="alice", chip_id="16Q-test")
