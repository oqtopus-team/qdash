"""Tests for the Bring-up v2 template."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pytest

from qdash.api.lib.flow_metadata import declared_session_name
from qdash.api.services.flow.validation import validate_flow_code
from qdash.common.config.plugins import get_tasks
from qdash.datamodel.calibration_spec import step_calls, step_name
from qdash.workflow.calibtasks import backend_tasks, generate_task_instances, is_mux_task
from qdash.workflow.planning.task_parameters import normalize_task_settings, validate_task_settings
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import effective_settings, names, settings

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask

bringupv2_module = importlib.import_module("qdash_qubex.templates.bringupv2")
bringup_module = importlib.import_module("qdash_qubex.templates.bringup")

FakeSession = fake_session_class()

MAPPING_RUN = {
    "power_range": {"value": (-15, 5, 15), "value_type": "np.arange"},
    "frequency_step": 0.020,
    "shots": 512,
    "interval": 1024,
}
# The run parameter that switches multiplexed measurement on, by task.
MULTIPLEX_PARAMETERS = {
    "CheckResonatorQubitMapping": "multiplex_readout",
    "CheckQubitSpectroscopy": "multiplex_qubits",
    "CheckControlAmplitude": "multiplex_qubits",
    "CheckAdaptiveChevron": "multiplex_qubits",
}


def _instances(calls: Any) -> dict[str, BaseTask]:
    tasks = backend_tasks("qubex")
    instances = {}
    for call, (task_name, task_settings) in zip(calls, effective_settings(calls), strict=True):
        normalized = normalize_task_settings(task_name, task_settings)
        validate_task_settings(tasks[task_name], task_name, normalized, source=call.name)
        instances.update(
            generate_task_instances(
                [task_name],
                {task_name: {"run": normalized["run"], "input": normalized["input"]}},
                "qubex",
            )
        )
    return instances


def test_bringupv2_configures_muxes_then_maps_between_spectroscopies(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv2_module, FakeSession)

    result = bringupv2_module.bringupv2(username="alice", chip_id="16Q-test", mux_ids=[0])

    assert [step_name(step) for step in result["steps"]] == ["configure_all", "bringup"]
    assert names(result["steps"][1].tasks) == [
        "CheckResonatorSpectroscopy",
        "CheckResonatorQubitMapping",
        "CheckQubitSpectroscopy",
        "CheckControlAmplitude",
        "CheckAdaptiveChevron",
    ]


def test_bringupv2_enables_every_multiplexed_measurement_by_default(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv2_module, FakeSession)

    result = bringupv2_module.bringupv2(username="alice", chip_id="16Q-test", mux_ids=[0])

    assert FakeSession.last_kwargs is not None
    assert FakeSession.last_kwargs["default_run_parameters"] == {
        "readout_duration": 1024,
        "interval": 150 * 1024,
    }
    assert effective_settings(result["steps"][1].tasks) == [
        ("CheckResonatorSpectroscopy", settings(run={"shots": 1024, "interval": 256})),
        ("CheckResonatorQubitMapping", settings(run={**MAPPING_RUN, "multiplex_readout": True})),
        (
            "CheckQubitSpectroscopy",
            settings(run={"shots": 1024, "interval": 1024, "multiplex_qubits": True}),
        ),
        ("CheckControlAmplitude", settings(run={"shots": 8192, "multiplex_qubits": True})),
        ("CheckAdaptiveChevron", settings(run={"shots": 256, "multiplex_qubits": True})),
    ]


def test_bringupv2_differs_from_bringup_only_in_mapping_and_multiplexing() -> None:
    v2_calls = []
    for call in bringupv2_module.BRINGUPV2_TASKS:
        if call.name == "CheckResonatorQubitMapping":
            continue
        dumped = call.model_dump()
        parameter = MULTIPLEX_PARAMETERS.get(call.name)
        if parameter is not None:
            multiplexed = dumped["run"].pop(parameter)
            assert multiplexed is True
        v2_calls.append(dumped)

    assert v2_calls == [call.model_dump() for call in bringup_module.BRINGUP_TASKS]


def test_bringupv2_requires_explicit_mux_ids(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv2_module, FakeSession)

    with pytest.raises(ValueError, match="mux_ids is required"):
        bringupv2_module.bringupv2(username="alice", chip_id="16Q-test")


def test_bringupv2_task_settings_match_task_specs(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv2_module, FakeSession)
    result = bringupv2_module.bringupv2(username="alice", chip_id="16Q-test", mux_ids=[0])
    calls = step_calls(result["steps"][1])

    assert set(names(calls)) <= set(get_tasks("qubex"))
    assert is_mux_task("CheckResonatorQubitMapping", "qubex")
    instances = _instances(calls)

    mapping = instances["CheckResonatorQubitMapping"]
    np.testing.assert_array_equal(mapping.run_parameters["power_range"].get_value(), [-15, 0])
    assert mapping.run_parameters["drive_power"].value is None
    assert mapping.run_parameters["frequency_step"].get_value() == pytest.approx(0.020)
    assert mapping.run_parameters["shots"].get_value() == 512
    assert mapping.run_parameters["interval"].get_value() == 1024.0
    assert mapping.run_parameters["multiplex_readout"].get_value() is True
    # Left unset so the task resolves it from the backend (0.375 GHz QuEL-1, 0.95 GHz QuEL-3).
    assert mapping.run_parameters["max_readout_span_ghz"].value is None
    assert mapping.run_parameters["continue_on_ambiguous"].get_value() is True

    for name in ("CheckQubitSpectroscopy", "CheckControlAmplitude"):
        assert instances[name].run_parameters["multiplex_qubits"].get_value() is True, name
    chevron = instances["CheckAdaptiveChevron"]
    assert chevron.run_parameters["multiplex_qubits"].get_value() is True
    assert chevron.run_parameters["max_readout_span_ghz"].value is None
    assert chevron.run_parameters["allow_adjacent_multiplex"].get_value() is False


def test_bringupv2_source_passes_flow_validation() -> None:
    module_file = bringupv2_module.__file__
    assert module_file is not None
    code = Path(module_file).read_text(encoding="utf-8")

    validate_flow_code(code, "bringupv2")
    assert declared_session_name(code, "bringupv2") == "Bring-up v2"


def test_bringupv2_is_listed_as_an_experimental_template() -> None:
    module_file = bringupv2_module.__file__
    assert module_file is not None
    templates = json.loads(Path(module_file).with_name("templates.json").read_text())

    entry = next(template for template in templates if template["id"] == "bringupv2")
    bringup_entry = next(template for template in templates if template["id"] == "bringup")
    assert set(entry) == set(bringup_entry)
    assert entry["filename"] == "bringupv2.py"
    assert entry["function_name"] == "bringupv2"
    assert entry["backend"] == "qubex"
    assert entry["name"] == "Bring-up v2 (Experimental)"
    assert entry["category"] == "experimental"
    assert entry["description"].startswith("Experimental: do not use in production.")
    assert "multiplex_readout" in entry["description"]
    assert "multiplex_qubits" in entry["description"]


def test_bringupv2_documents_experimental_shim_and_batch_limits() -> None:
    from qdash.workflow.execution.barriers.mux_execution import batch_capable_tasks

    capable = batch_capable_tasks("qubex")
    unsupported = [name for name in names(bringupv2_module.BRINGUPV2_TASKS) if not capable[name]]

    assert unsupported == []
    mux_level = [
        name for name in names(bringupv2_module.BRINGUPV2_TASKS) if is_mux_task(name, "qubex")
    ]
    assert mux_level == ["CheckResonatorSpectroscopy", "CheckResonatorQubitMapping"]
    docstring = bringupv2_module.bringupv2.__doc__ or ""
    batch_note = docstring.split('"simultaneous_spectroscopy"', 1)[1]
    assert all(name in batch_note for name in mux_level)
    assert "rejected before any hardware work" in " ".join(batch_note.split())
    module_doc = bringupv2_module.__doc__ or ""
    assert "Experimental" in module_doc
    assert "Experimental" in docstring
    assert "qdash_qubex.tasks._multiplexed" in module_doc
    assert all(name in module_doc for name in ("``sweep``", "``cw``", "``chevron``"))


def test_simultaneous_spectroscopy_preflight_rejects_the_bringupv2_tasks() -> None:
    from types import SimpleNamespace

    from qdash.datamodel.task_call import StepCalls, normalize_calls
    from qdash.workflow.execution.barriers.one_qubit_strategy import OneQubitStageRunner

    session = SimpleNamespace(backend_name="qubex", task_parameters={})
    runner = OneQubitStageRunner(cast("Any", session))
    plan = StepCalls(step_id="bringup", calls=normalize_calls(bringupv2_module.BRINGUPV2_TASKS))

    with pytest.raises(ValueError, match="simultaneous_spectroscopy cannot run this step") as error:
        runner.preflight_batch(plan)

    message = str(error.value)
    assert "(CheckResonatorQubitMapping): task is MUX-level" in message
    assert "(CheckResonatorSpectroscopy): task is MUX-level" in message
