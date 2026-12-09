"""Tests for the Bring-up v3 template."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from qdash.api.services.flow.flow_metadata import declared_session_name
from qdash.api.services.flow.validation import validate_flow_code
from qdash.common.config.backend import get_tasks
from qdash.workflow.calibtasks.active_protocols import generate_task_instances, is_mux_task
from qdash.workflow.calibtasks.base import BaseTask
from qdash.workflow.engine.task_parameters import normalize_task_settings, validate_task_settings
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import effective_settings, names, settings

bringupv3_module = importlib.import_module("qdash.workflow.templates.bringupv3")
bringupv2_module = importlib.import_module("qdash.workflow.templates.bringupv2")

FakeCalibService = fake_session_class()

MAPPING_RUN = {
    "power_range": {"value": (-15, 5, 15), "value_type": "np.arange"},
    "frequency_step": 0.020,
    "shots": 512,
    "interval": 1024,
}


FLAGS = (
    "multiplex_readout",
    "multiplex_spectroscopy",
    "multiplex_control_amplitude",
    "multiplex_chevron",
)
# The run parameter each template flag sets, by task.
FLAG_PARAMETERS = {
    "CheckResonatorQubitMapping": ("multiplex_readout", "multiplex_readout"),
    "CheckQubitSpectroscopy": ("multiplex_spectroscopy", "multiplex_qubits"),
    "CheckControlAmplitude": ("multiplex_control_amplitude", "multiplex_qubits"),
    "CheckAdaptiveChevron": ("multiplex_chevron", "multiplex_qubits"),
}


def _task_instances(monkeypatch: pytest.MonkeyPatch, **flags: bool) -> dict[str, BaseTask]:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)
    result = bringupv3_module.bringupv3(
        username="alice",
        chip_id="16Q-test",
        mux_ids=[0],
        multiplex_readout=flags.get("multiplex_readout", True),
        multiplex_spectroscopy=flags.get("multiplex_spectroscopy", True),
        multiplex_control_amplitude=flags.get("multiplex_control_amplitude", True),
        multiplex_chevron=flags.get("multiplex_chevron", True),
    )
    return _instances(result["steps"][1].calls())


def _instances(calls: Any) -> dict[str, BaseTask]:
    registry = BaseTask.registry["qubex"]
    instances = {}
    for call, (task_name, task_settings) in zip(calls, effective_settings(calls), strict=True):
        normalized = normalize_task_settings(task_name, task_settings)
        validate_task_settings(registry[task_name], task_name, normalized, source=call.name)
        instances.update(
            generate_task_instances(
                [task_name],
                {task_name: {"run": normalized["run"], "input": normalized["input"]}},
                "qubex",
            )
        )
    assert set(names(calls)) <= set(get_tasks("qubex"))
    return instances


def _mapping_instance(
    monkeypatch: pytest.MonkeyPatch, *, multiplex_readout: bool = True
) -> BaseTask:
    return _task_instances(monkeypatch, multiplex_readout=multiplex_readout)[
        "CheckResonatorQubitMapping"
    ]


def test_bringupv3_runs_the_bringupv2_task_order(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    result = bringupv3_module.bringupv3(username="alice", chip_id="16Q-test", mux_ids=[0])

    assert [step.name for step in result["steps"]] == ["configure_all", "bringup"]
    assert names(result["steps"][1].tasks) == names(bringupv2_module.BRINGUPV2_TASKS)


def test_bringupv3_enables_every_multiplexed_measurement_by_default(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    result = bringupv3_module.bringupv3(username="alice", chip_id="16Q-test", mux_ids=[0])

    assert FakeCalibService.last_kwargs is not None
    assert FakeCalibService.last_kwargs["default_run_parameters"] == {
        "readout_duration": 1024,
        "interval": 150 * 1024,
    }
    assert effective_settings(result["steps"][1].tasks) == [
        ("CheckResonatorSpectroscopy", settings(run={"shots": 1024, "interval": 0})),
        ("CheckResonatorQubitMapping", settings(run={**MAPPING_RUN, "multiplex_readout": True})),
        (
            "CheckQubitSpectroscopy",
            settings(run={"shots": 1024, "interval": 1024, "multiplex_qubits": True}),
        ),
        ("CheckControlAmplitude", settings(run={"shots": 8192, "multiplex_qubits": True})),
        ("CheckAdaptiveChevron", settings(run={"shots": 256, "multiplex_qubits": True})),
    ]


def test_bringupv3_multiplex_toggle_restores_bringupv2_mapping(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    result = bringupv3_module.bringupv3(
        username="alice", chip_id="16Q-test", mux_ids=[0], multiplex_readout=False
    )

    mapping = dict(effective_settings(result["steps"][1].tasks))["CheckResonatorQubitMapping"]
    assert mapping == settings(run={**MAPPING_RUN, "multiplex_readout": False})


def test_bringupv3_multiplex_chevron_toggle_restores_bringupv2_chevron(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    result = bringupv3_module.bringupv3(
        username="alice", chip_id="16Q-test", mux_ids=[0], multiplex_chevron=False
    )

    tasks = dict(effective_settings(result["steps"][1].tasks))
    assert tasks["CheckAdaptiveChevron"] == settings(run={"shots": 256, "multiplex_qubits": False})
    assert tasks["CheckResonatorQubitMapping"] == settings(
        run={**MAPPING_RUN, "multiplex_readout": True}
    )


@pytest.mark.parametrize(
    "flags",
    [
        dict.fromkeys(FLAGS, True),
        dict.fromkeys(FLAGS, False),
        *({**dict.fromkeys(FLAGS, True), flag: False} for flag in FLAGS),
        *({**dict.fromkeys(FLAGS, False), flag: True} for flag in FLAGS),
    ],
)
def test_bringupv3_differs_from_bringupv2_only_in_multiplex_flags(flags: dict[str, bool]) -> None:
    v3_calls = [call.model_dump() for call in bringupv3_module.bringupv3_tasks(**flags)]
    v2_calls = [call.model_dump() for call in bringupv2_module.BRINGUPV2_TASKS]
    for v3, v2 in zip(v3_calls, v2_calls, strict=True):
        if v3["name"] in FLAG_PARAMETERS:
            flag, parameter = FLAG_PARAMETERS[v3["name"]]
            value = v3["run"].pop(parameter)
            assert value is flags[flag]
        assert v3 == v2


def test_bringupv3_without_multiplexing_runs_bringupv2_settings(monkeypatch) -> None:
    """Every flag off gives each task the run parameters Bring-up v2 gives it."""
    v3 = _task_instances(monkeypatch, **dict.fromkeys(FLAGS, False))
    install_fake_session(monkeypatch, bringupv2_module, FakeCalibService)
    v2_result = bringupv2_module.bringupv2(username="alice", chip_id="16Q-test", mux_ids=[0])
    v2 = _instances(v2_result["steps"][1].calls())

    assert v3.keys() == v2.keys()
    for name, task in v3.items():
        v3_values = {key: model.model_dump() for key, model in task.run_parameters.items()}
        v2_values = {key: model.model_dump() for key, model in v2[name].run_parameters.items()}
        assert v3_values == v2_values, name


@pytest.mark.parametrize("flag", FLAGS)
def test_bringupv3_flag_reaches_only_its_task(monkeypatch, flag: str) -> None:
    instances = _task_instances(monkeypatch, **{**dict.fromkeys(FLAGS, True), flag: False})

    for name, (task_flag, parameter) in FLAG_PARAMETERS.items():
        value = instances[name].run_parameters[parameter].get_value()
        assert value is (task_flag != flag), name


def test_bringupv3_requires_explicit_mux_ids(monkeypatch) -> None:
    install_fake_session(monkeypatch, bringupv3_module, FakeCalibService)

    with pytest.raises(ValueError, match="mux_ids is required"):
        bringupv3_module.bringupv3(username="alice", chip_id="16Q-test")


def test_bringupv3_task_settings_match_task_specs(monkeypatch) -> None:
    mapping = _mapping_instance(monkeypatch)

    assert is_mux_task("CheckResonatorQubitMapping", "qubex")
    np.testing.assert_array_equal(mapping.run_parameters["power_range"].get_value(), [-15, 0])
    assert mapping.run_parameters["frequency_step"].get_value() == pytest.approx(0.020)
    assert mapping.run_parameters["shots"].get_value() == 512
    assert mapping.run_parameters["interval"].get_value() == 1024.0
    assert mapping.run_parameters["multiplex_readout"].get_value() is True
    assert mapping.run_parameters["max_readout_span_ghz"].get_value() == pytest.approx(0.375)


def test_bringupv3_disabled_multiplexing_reaches_the_task(monkeypatch) -> None:
    mapping = _mapping_instance(monkeypatch, multiplex_readout=False)

    assert mapping.run_parameters["multiplex_readout"].get_value() is False


@pytest.mark.parametrize("multiplex_chevron", [True, False])
def test_bringupv3_chevron_multiplexing_reaches_the_task(
    monkeypatch, multiplex_chevron: bool
) -> None:
    chevron = _task_instances(monkeypatch, multiplex_chevron=multiplex_chevron)[
        "CheckAdaptiveChevron"
    ]

    assert chevron.run_parameters["multiplex_qubits"].get_value() is multiplex_chevron
    assert chevron.run_parameters["max_readout_span_ghz"].get_value() == pytest.approx(0.375)
    assert chevron.run_parameters["allow_adjacent_multiplex"].get_value() is False


def test_bringupv3_source_passes_flow_validation() -> None:
    module_file = bringupv3_module.__file__
    assert module_file is not None
    code = Path(module_file).read_text(encoding="utf-8")

    validate_flow_code(code, "bringupv3")
    assert declared_session_name(code, "bringupv3") == "Bring-up v3"


def test_bringupv3_is_listed_as_a_beta_template() -> None:
    module_file = bringupv3_module.__file__
    assert module_file is not None
    templates = json.loads(Path(module_file).with_name("templates.json").read_text())

    entry = next(template for template in templates if template["id"] == "bringupv3")
    v2_entry = next(template for template in templates if template["id"] == "bringupv2")
    assert set(entry) == set(v2_entry)
    assert entry["name"] == "Bring-up v3 (Beta)"
    assert entry["filename"] == "bringupv3.py"
    assert entry["function_name"] == "bringupv3"
    assert entry["backend"] == "qubex"
    assert entry["category"] == "production"
    assert entry["description"].startswith("Beta: do not use in production.")
    for flag in FLAGS:
        assert f"{flag}=False" in entry["description"]


def test_bringupv3_documents_beta_shim_and_batch_limits() -> None:
    from qdash.workflow.service.one_qubit_stage_runner import batch_capable_tasks

    capable = batch_capable_tasks("qubex")
    tasks = bringupv3_module.bringupv3_tasks()
    unsupported = [name for name in names(tasks) if not capable[name]]

    assert unsupported == ["CheckResonatorQubitMapping"]
    docstring = bringupv3_module.bringupv3.__doc__ or ""
    batch_note = docstring.split('"simultaneous_spectroscopy"', 1)[1]
    assert all(name in batch_note for name in unsupported)
    module_doc = bringupv3_module.__doc__ or ""
    assert "Beta" in module_doc
    assert "qdash.workflow.calibtasks.qubex._multiplexed" in module_doc
    assert all(name in module_doc for name in ("``sweep``", "``cw``", "``chevron``"))
