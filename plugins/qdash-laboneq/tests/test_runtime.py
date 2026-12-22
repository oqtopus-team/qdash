"""The runtime runner on the fake LabOne Q API: one native path, two explicitly separate modes."""

from __future__ import annotations

import json
from importlib.util import find_spec
from typing import TYPE_CHECKING

import numpy as np
import pytest
from fake_laboneq import PLACEHOLDER, FakeLab, fake_api, request
from helpers import backend_options, qpu_document
from typing_extensions import override

from qdash_laboneq.backend.config import LabOneQBackendOptions
from qdash_laboneq.backend.documents import LabOneQConfigError
from qdash_laboneq.backend.preflight import load_setup
from qdash_laboneq.backend.replay import SyntheticResponse, write_recording
from qdash_laboneq.backend.runtime import (
    MISSING_LABONEQ_MESSAGE,
    LabOneQRuntimeRunner,
    load_laboneq_api,
    open_laboneq_runner,
)

if TYPE_CHECKING:
    from pathlib import Path


def runner(lab: FakeLab, mode: str = "emulation", **overrides: object) -> LabOneQRuntimeRunner:
    options = LabOneQBackendOptions.from_mapping(backend_options(mode, **overrides))
    return open_laboneq_runner(options, load_setup(options), api=fake_api(lab))


def test_hardware_connects_to_the_data_server_and_returns_the_measurement(lab: FakeLab) -> None:
    live = runner(lab, "hardware", server_port=8010, setup_name="lab")
    result = live.run(request("lifetime_measurement"))

    assert lab.connects == [{"do_emulation": False, "timeout": 5.0}]
    [setup] = lab.device_setups
    assert (setup["host"], setup["port"], setup["name"]) == ("dataserver.lab.test", 8010, "lab")
    assert setup["text"].startswith("# LabOne Q device setup descriptor")
    assert result.origin == "hardware"
    assert result.is_measured
    assert not np.any(result.data == PLACEHOLDER)
    assert set(result.cal_traces) == {"g", "e"}
    assert result.metadata["handles"] == {
        "q0/result": ["q0"],
        "q0/cal_trace/g": [],
        "q0/cal_trace/e": [],
    }
    assert "emulator_placeholder" not in result.metadata
    assert result.metadata["mode"] == "hardware"


def test_emulation_runs_the_same_native_experiment_and_replaces_the_placeholders(
    lab: FakeLab,
) -> None:
    live = runner(lab)
    req = request("ramsey")
    result = live.run(req)

    assert lab.connects == [{"do_emulation": True, "timeout": 5.0}]
    assert lab.device_setups[0]["host"] == "localhost"
    [experiment] = lab.experiments
    assert experiment.kind == "ramsey"
    assert experiment.detunings == [1e6]
    assert experiment.options == {"count": 16}
    np.testing.assert_array_equal(experiment.sweep, req.sweep)
    assert result.origin == "emulation_synthetic"
    assert not result.is_measured
    assert result.metadata["emulator_placeholder"] is True
    assert result.metadata["replay_model"].startswith("qdash_laboneq.synthetic_transmon")
    assert not np.any(result.data == PLACEHOLDER)
    # The native shape and calibration handles are kept.
    assert result.data.shape == (req.points,)
    assert set(result.cal_traces) == {"g", "e"}


def test_emulation_data_are_deterministic_and_follow_the_seed(lab: FakeLab) -> None:
    first = runner(lab).run(request("amplitude_rabi")).data
    again = runner(lab).run(request("amplitude_rabi")).data
    other = runner(lab, replay_seed=5).run(request("amplitude_rabi")).data
    np.testing.assert_array_equal(first, again)
    assert not np.array_equal(first, other)


def test_temporary_parameters_apply_to_a_copy_of_the_quantum_element(lab: FakeLab) -> None:
    live = runner(lab, "hardware")
    live.run(
        request("qubit_spectroscopy", temporary_parameters={"readout_resonator_frequency": 7.2e9})
    )
    live.run(request("qubit_spectroscopy"))
    first, second = lab.experiments
    assert first.qubit.parameters.readout_resonator_frequency == 7.2e9
    assert second.qubit.parameters.readout_resonator_frequency == 7.1e9


def test_the_mode_alone_decides_the_data_source(lab: FakeLab) -> None:
    options = LabOneQBackendOptions.from_mapping(backend_options("hardware"))
    with pytest.raises(ValueError, match="hardware must not have one"):
        LabOneQRuntimeRunner(
            options, load_setup(options), fake_api(lab), replay=SyntheticResponse()
        )
    emulation = LabOneQBackendOptions.from_mapping(backend_options())
    with pytest.raises(ValueError, match="Emulation needs a replay source"):
        LabOneQRuntimeRunner(emulation, load_setup(emulation), fake_api(lab), replay=None)


def test_a_replay_of_another_shape_is_refused(lab: FakeLab) -> None:
    live = runner(lab)

    class WrongShape(SyntheticResponse):
        @override
        def acquire(self, request, element, cal_states):
            data = super().acquire(request, element, cal_states)
            return type(data)(np.zeros(3), data.cal_traces, data.origin)

    live._replay = WrongShape()
    with pytest.raises(ValueError, match="the emulated acquisition has"):
        live.run(request("lifetime_measurement"))


def test_recorded_replays_are_used_verbatim_and_never_fall_back(
    lab: FakeLab, tmp_path: Path
) -> None:
    hardware = runner(lab, "hardware")
    measured = hardware.run(request("lifetime_measurement"))
    write_recording(measured, tmp_path, hardware.setup.qpu.element("q0"))

    replayed = runner(lab, replay_dir=str(tmp_path)).run(request("lifetime_measurement"))
    assert replayed.origin == "emulation_replay"
    np.testing.assert_allclose(replayed.data, measured.data)
    assert replayed.cal_traces == measured.cal_traces
    assert replayed.metadata["recorded_from"] == "hardware"

    with pytest.raises(LabOneQConfigError, match="No replay recording"):
        runner(lab, replay_dir=str(tmp_path)).run(request("amplitude_rabi"))
    shorter = request("lifetime_measurement", sweep=np.linspace(0, 50e-6, 11))
    with pytest.raises(LabOneQConfigError, match="another sweep"):
        runner(lab, replay_dir=str(tmp_path)).run(shorter)
    recording = tmp_path / "lifetime_measurement" / "q0.json"
    document = json.loads(recording.read_text())
    document["cal_traces"] = {}
    recording.write_text(json.dumps(document))
    with pytest.raises(LabOneQConfigError, match="calibration traces"):
        runner(lab, replay_dir=str(tmp_path)).run(request("lifetime_measurement"))


def test_a_failed_connect_disconnects_the_native_session(lab: FakeLab) -> None:
    lab.fail_connect = ConnectionError("data server refused")
    with pytest.raises(ConnectionError, match="data server refused"):
        runner(lab, "hardware")
    assert lab.disconnects == 1


def test_abort_and_close_disconnect(lab: FakeLab) -> None:
    live = runner(lab)
    live.abort()
    live.close()
    assert lab.disconnects == 2
    assert "fake-laboneq 0.0, emulation" in live.version()


@pytest.mark.skipif(find_spec("laboneq") is not None, reason="laboneq is installed")
def test_loading_the_api_without_the_extra_names_it() -> None:
    with pytest.raises(ImportError, match=r"qdash-laboneq\[backend\]"):
        load_laboneq_api()
    assert "backend extra" in MISSING_LABONEQ_MESSAGE


def test_a_recording_replays_only_for_the_same_acquisition_settings(
    lab: FakeLab, tmp_path: Path
) -> None:
    hardware = runner(lab, "hardware")
    q0 = hardware.setup.qpu.element("q0")
    write_recording(hardware.run(request("ramsey")), tmp_path, q0)
    replaying = runner(lab, replay_dir=str(tmp_path))
    assert replaying.run(request("ramsey")).origin == "emulation_replay"

    other_detuning = request("ramsey", options={"count": 16, "detuning": 2e6})
    other_count = request("ramsey", options={"count": 32, "detuning": 1e6})
    other_drive = request("ramsey", temporary_parameters={"resonance_frequency_ge": 5.001e9})
    for changed in (other_detuning, other_count, other_drive):
        with pytest.raises(LabOneQConfigError, match="other acquisition settings"):
            replaying.run(changed)

    # A changed baseline, such as a new drive frequency in the QPU, invalidates it too.
    document = qpu_document()
    document["__data__"]["quantum_elements"][0]["__data__"]["parameters"][
        "resonance_frequency_ge"
    ] = 5.002e9
    with pytest.raises(LabOneQConfigError, match="other acquisition settings"):
        runner(lab, replay_dir=str(tmp_path), qpu=document).run(request("ramsey"))


@pytest.mark.parametrize("component", ["real", "imag"])
def test_a_recording_with_a_short_component_is_refused(
    lab: FakeLab, tmp_path: Path, component: str
) -> None:
    hardware = runner(lab, "hardware")
    write_recording(
        hardware.run(request("lifetime_measurement")), tmp_path, hardware.setup.qpu.element("q0")
    )
    recording = tmp_path / "lifetime_measurement" / "q0.json"
    document = json.loads(recording.read_text())
    # NumPy would broadcast a one-point component over the sweep.
    document["result"][component] = document["result"][component][:1]
    recording.write_text(json.dumps(document))
    with pytest.raises(LabOneQConfigError, match=rf"result\.{component} has shape \(1,\)"):
        runner(lab, replay_dir=str(tmp_path)).run(request("lifetime_measurement"))
