"""The five-task calibration workflow end to end, the way QDash chains it.

Each task reads what the ones before it stored, as the calibration session resolves inputs
from the database. On the dummy target the workflow completes with nontrivial fitted values,
figures, and recorded dependencies, all marked as replay; on the (fake) hardware target the
same workflow acquires live, and accepted outputs can then be exported to the native
quantum device.
"""

from __future__ import annotations

import pytest
from fake_qblox import LIVE_PI_AMPLITUDE, LIVE_QUBIT_OFFSET_HZ
from task_helpers import StoredCalibration, execute

from qdash.plugin_sdk import ConfigPersistenceCapability
from qdash_qblox.backend.config import read_json_document
from qdash_qblox.replay_fixtures import MODELS
from qdash_qblox.tasks.registry import ONE_QUBIT_COARSE_TASKS

EXPECTED_OUTPUTS = {
    "CheckResonatorSpectroscopy": {"readout_frequency"},
    "CheckQubitSpectroscopy": {"qubit_frequency"},
    "CheckRabi": {"pi_amplitude", "rabi_amplitude"},
    "CheckT1": {"t1"},
    "CheckRamsey": {"t2_star", "ramsey_frequency"},
}


def run_workflow(backend, qid):
    stored = StoredCalibration()
    backend.bind_calibration_data_provider(stored)
    backend.connect()
    results = {}
    for task_cls in ONE_QUBIT_COARSE_TASKS:
        task = task_cls()
        run, raw, post = execute(task, backend, qid)
        assert post.validation_error is None, (task_cls.name, post.validation_error)
        stored.store(qid, post.output_parameters)
        results[task_cls.name] = (task, run, raw, post)
    backend.disconnect()
    return stored, results


@pytest.mark.parametrize(("qid", "element"), [("0", "q0"), ("1", "q1")])
def test_the_workflow_completes_on_the_dummy_target_as_labeled_replay(make_backend, qid, element):
    stored, results = run_workflow(make_backend("dummy"), qid)
    model = MODELS[element]

    for name, (_, run, raw, post) in results.items():
        assert set(post.output_parameters) == EXPECTED_OUTPUTS[name]
        assert post.figures
        assert raw[0].source_type.endswith(":replay")
        assert run.raw_result.provenance["replay_origin"] == "synthetic"
        assert post.warnings[0].code == "replay_data"

    values = stored.data[qid]
    assert values["pi_amplitude"]["value"] == pytest.approx(model.pi_amplitude, rel=0.02)
    assert values["t1"]["value"] == pytest.approx(model.t1_ns / 1e3, rel=0.1)
    assert values["t2_star"]["value"] == pytest.approx(model.t2_star_ns / 1e3, rel=0.15)
    assert values["ramsey_frequency"]["value"] == pytest.approx(0.5, rel=0.02)
    assert values["t1"]["unit"] == "μs"
    assert values["ramsey_frequency"]["unit"] == "MHz"


def test_dependencies_are_recorded_as_resolved_inputs(make_backend):
    _, results = run_workflow(make_backend("dummy"), "0")
    qubit = results["CheckQubitSpectroscopy"][3].output_parameters["qubit_frequency"].value
    rabi_task = results["CheckRabi"][0]
    assert rabi_task.input_parameters["qubit_frequency"].value == qubit
    ramsey_run = results["CheckRamsey"][1]
    assert ramsey_run.raw_result.request.inputs["qubit_frequency_hz"] == pytest.approx(qubit * 1e9)
    # The fitted inputs differ from the ones the replay was recorded at, and the result says
    # so instead of presenting the replay as a response to them.
    assert "qubit_frequency_hz" in ramsey_run.raw_result.provenance["replay_inputs_differ"]
    ramsey_post = results["CheckRamsey"][3]
    assert [w.code for w in ramsey_post.warnings] == ["replay_data", "replay_inputs_differ"]


def test_the_workflow_acquires_live_on_hardware_and_exports_accepted_values(
    make_backend, tmp_path, fake_qblox
):
    target = tmp_path / "quantum_device.json"
    backend = make_backend("hardware", quantum_device_export=str(target))
    stored, results = run_workflow(backend, "0")

    for _, run, raw, post in results.values():
        assert run.raw_result.origin == "live"
        assert raw[0].source_type.endswith(":live")
        assert post.warnings == []
    values = stored.data["0"]
    assert values["qubit_frequency"]["value"] == pytest.approx(
        (5.1e9 + LIVE_QUBIT_OFFSET_HZ) / 1e9, abs=2e-5
    )
    assert values["pi_amplitude"]["value"] == pytest.approx(LIVE_PI_AMPLITUDE, rel=0.02)
    # Measuring alone never wrote the native file.
    assert not target.exists()

    updater = backend.get_capability(ConfigPersistenceCapability).create_params_updater(None)
    for _, _, _, post in results.values():
        updater.update("0", post.output_parameters)
    exported = read_json_document(target)["elements"]["q0"]
    assert exported["clock_freqs"]["f01"] == pytest.approx(values["qubit_frequency"]["value"] * 1e9)
    assert exported["rxy"]["amp180"] == pytest.approx(values["pi_amplitude"]["value"])

    # The next connect loads the exported device, and the round trip is exact.
    backend = make_backend(
        "hardware", quantum_device=str(target), quantum_device_export=str(target)
    )
    backend.connect()
    agent = fake_qblox.FakeHardwareAgent.instances[-1]
    assert agent.quantum_device.get_element("q0").f01 == exported["clock_freqs"]["f01"]
    backend.disconnect()
