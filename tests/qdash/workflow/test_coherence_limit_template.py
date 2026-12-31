"""Verify the coherence limit template steps and call settings."""

from __future__ import annotations

import importlib

import pytest

from qdash.datamodel.calibration_spec import OneQubitStep, TwoQubitStep, step_name
from qdash.workflow.service.targets import MuxTargets, QubitTargets
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import effective_settings, settings

coherence_limit_module = importlib.import_module("qdash_qubex.templates.coherence_limit")


FakeSession = fake_session_class()


@pytest.fixture(autouse=True)
def fake_calibration_service(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_session(monkeypatch, coherence_limit_module, FakeSession)


def test_coherence_limit_sets_the_1q_gate_duration_on_its_call() -> None:
    result = coherence_limit_module.coherence_limit(
        username="alice", chip_id="64Q", qids=["0", "1"], execution_mode="sequential"
    )

    one_qubit, two_qubit = result["steps"]
    assert isinstance(one_qubit, OneQubitStep)
    assert step_name(one_qubit) == "coherence_limit_1q"
    assert one_qubit.execution_mode == "sequential"
    assert isinstance(two_qubit, TwoQubitStep)
    assert step_name(two_qubit) == "coherence_limit_2q"
    # The qubex-cr planner selects the pairs on Workflow Core V2.
    assert result["definitions"][1].scheduler == "qubex-cr"
    assert effective_settings(one_qubit.tasks) == [
        ("Check1QGateCoherenceLimit", settings(run={"drag_hpi_duration": 16})),
    ]
    # The 2Q limit keeps the task's own defaults; nothing else is configured.
    assert effective_settings(two_qubit.tasks) == [("Check2QGateCoherenceLimit", settings())]
    assert result["kwargs"] == {"flow_name": None, "tags": None, "project_id": None}


def test_coherence_limit_prefers_mux_targets_and_requires_targets() -> None:
    result = coherence_limit_module.coherence_limit(
        username="alice", chip_id="64Q", mux_ids=[0], exclude_qids=["2"], qids=["8"]
    )

    assert isinstance(result["targets"], MuxTargets)
    assert result["targets"].mux_ids == [0]
    assert result["targets"].exclude_qids == ["2"]
    assert result["steps"][0].execution_mode == "parallel_by_mux"

    qubits = coherence_limit_module.coherence_limit(username="alice", chip_id="64Q", qids=["0"])
    assert isinstance(qubits["targets"], QubitTargets)
    with pytest.raises(ValueError, match="mux_ids or qids is required"):
        coherence_limit_module.coherence_limit(username="alice", chip_id="64Q")
