"""The five tasks on real tergite-tuner in dummy mode; skipped without tergite-tuner.

Run on Python 3.13 with the plugin's ``backend`` extra installed, as the README describes.
The dummy models place the resonator and qubit at the generated device's priors, return a pi
amplitude of 0.5, detune the qubit 200 kHz for Ramsey, and decay with a T1 of 60 μs.
"""

from __future__ import annotations

import json
import math
import textwrap
from collections.abc import Mapping
from pathlib import Path

import numpy as np
import pytest

from qdash.plugin_sdk import FigureArtifact, PreFitRawData
from qdash_tergite_emulator.backend import TergiteEmulatorBackend
from qdash_tergite_emulator.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)

pytest.importorskip("tergite_tuner")

# Imported normally, so a broken runtime fails the suite instead of skipping it.
from qdash_tergite_emulator.backend import runtime

pytestmark = pytest.mark.real_backend

CHAIN = (CheckResonatorSpectroscopy, CheckQubitSpectroscopy, CheckRabi, CheckRamsey, CheckT1)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def make_backend(store, **options):
    backend = TergiteEmulatorBackend({"chip_id": "emu", "backend_options": options})
    backend.bind_calibration_data_provider(store)
    return backend


def execute(task_class, backend, store, qid):
    task = task_class()
    task.resolve_inputs(backend, qid)
    task.prepare_run(backend, qid)
    run_result = task.run(backend, qid)
    raw_data = task.extract_raw_data(backend, qid, run_result)
    result = task.postprocess(backend, qid, run_result)
    assert result.validation_error is None, (task_class.name, result.validation_error)
    store.publish(qid, result.output_parameters)
    return raw_data, result


def thaw(value):
    """Return a frozen FigureArtifact JSON value as plain dicts and lists."""
    if isinstance(value, Mapping):
        return {key: thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw(item) for item in value]
    return value


def assert_figure(result):
    [figure] = result.figures
    assert isinstance(figure, FigureArtifact)
    assert figure.png_bytes is not None
    assert figure.png_bytes.startswith(PNG_SIGNATURE)
    plotly = figure.plotly_json
    assert plotly is not None
    assert plotly["data"]
    for trace in plotly["data"]:
        assert len(trace["x"]) == len(trace["y"]) > 1
        assert all(v is not None and math.isfinite(v) for v in trace["y"])
    # QDash writes the JSON with allow_nan=False.
    json.dumps(thaw(plotly), allow_nan=False)


def assert_raw_s21(raw_data, node):
    [raw] = raw_data
    assert isinstance(raw, PreFitRawData)
    assert raw.source_type == f"tergite_tuner.{node}"
    assert np.iscomplexobj(raw.data)
    assert np.all(np.isfinite(raw.data))
    assert raw.data.shape == tuple(len(values) for values in raw.axes.values())


def test_resonator_and_qubit_spectroscopy_find_the_priors(store, tmp_path):
    backend = make_backend(store, data_dir=str(tmp_path))
    resonator_hz, f01_hz = runtime.qubit_priors("q00")
    try:
        raw, resonator = execute(CheckResonatorSpectroscopy, backend, store, "0")
        assert resonator.output_parameters["readout_frequency"].value == pytest.approx(
            resonator_hz / 1e9, abs=1e-3
        )
        assert_figure(resonator)
        assert_raw_s21(raw, "resonator_spectroscopy")
        assert raw[0].data.shape == (91,)

        raw, qubit = execute(CheckQubitSpectroscopy, backend, store, "0")
        assert qubit.output_parameters["qubit_frequency"].value == pytest.approx(
            f01_hz / 1e9, abs=1e-3
        )
        assert_figure(qubit)
        assert_raw_s21(raw, "qubit_01_spectroscopy")
        assert set(raw[0].axes) == {"spec_pulse_amplitudes", "spec_frequencies"}
        assert "tergite-tuner 2026." in backend.version()
    finally:
        backend.disconnect()
    # Run folders are removed unless keep_data_files is set.
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("qid", ["0", "6", "13"])
def test_the_full_chain_calibrates_each_qubit(store, tmp_path, qid):
    backend = make_backend(store, data_dir=str(tmp_path))
    resonator_hz, f01_hz = runtime.qubit_priors(f"q{int(qid):02d}")
    results = {}
    try:
        for task_class in CHAIN:
            raw_data, result = execute(task_class, backend, store, qid)
            assert_figure(result)
            assert_raw_s21(raw_data, task_class.node)
            results[task_class.name] = result
    finally:
        backend.disconnect()

    def value(task, name):
        return results[task].output_parameters[name].value

    assert value("CheckResonatorSpectroscopy", "readout_frequency") == pytest.approx(
        resonator_hz / 1e9, abs=1e-3
    )
    spectroscopy_ghz = value("CheckQubitSpectroscopy", "qubit_frequency")
    assert spectroscopy_ghz == pytest.approx(f01_hz / 1e9, abs=1e-3)
    assert value("CheckRabi", "pi_amplitude") == pytest.approx(0.5, abs=0.05)
    assert value("CheckRabi", "pi_duration") == pytest.approx(28.0)
    # Ramsey refines the stored frequency by the dummy qubit's 200 kHz detuning.
    refined_ghz = value("CheckRamsey", "qubit_frequency")
    assert 50e3 < abs(refined_ghz - spectroscopy_ghz) * 1e9 < 1e6
    assert store.data[qid]["qubit_frequency"]["value"] == refined_ghz
    assert value("CheckT1", "t1") == pytest.approx(60.0, rel=0.1)
    for result in results.values():
        for output in result.output_parameters.values():
            assert output.value is not None
            assert math.isfinite(output.value)
            assert output.value > 0


def test_a_node_without_its_upstream_calibration_fails(store, tmp_path):
    backend = make_backend(store, data_dir=str(tmp_path))
    try:
        # QDash refuses to run a task whose required inputs are not stored.
        with pytest.raises(ValueError, match="Required input parameter 'readout_frequency'"):
            CheckRabi().resolve_inputs(backend, "0")
        # Run anyway, and Tergite cannot compile a schedule without the readout clock.
        task = CheckRabi()
        task.prepare_run(backend, "0")
        with pytest.raises(ValueError, match="undefined"):
            task.run(backend, "0")
    finally:
        backend.disconnect()
    assert list(tmp_path.iterdir()) == []


def test_qblox_assembler_files_stay_out_of_the_working_directory(store, tmp_path, monkeypatch):
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.chdir(caller)
    backend = make_backend(store, data_dir="out", keep_data_files=True)
    try:
        execute(CheckResonatorSpectroscopy, backend, store, "0")
        execute(CheckQubitSpectroscopy, backend, store, "0")
    finally:
        backend.disconnect()
    # Qblox's dummy transport writes these into the current directory: the run's folder.
    assert not (caller / "tmp.q1asm").exists()
    assert not (caller / "tmp.hex").exists()
    assert len(list((caller / "out").rglob("tmp.q1asm"))) == 2
    assert Path.cwd() == caller
    # A relative data_dir resolves against the caller's directory, not a run's.
    assert {path.name for path in caller.iterdir()} == {"out"}


def test_removed_run_files_take_the_assembler_files_with_them(store, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    backend = make_backend(store, data_dir="out")
    try:
        execute(CheckResonatorSpectroscopy, backend, store, "0")
    finally:
        backend.disconnect()
    assert {path.name for path in tmp_path.iterdir()} == {"out"}
    assert list((tmp_path / "out").iterdir()) == []


def test_kept_run_files_hold_the_dataset_and_plot(store, tmp_path):
    backend = make_backend(store, data_dir=str(tmp_path), keep_data_files=True)
    try:
        execute(CheckResonatorSpectroscopy, backend, store, "0")
    finally:
        backend.disconnect()
    assert len(list(tmp_path.rglob("dataset_resonator_spectroscopy.hdf5"))) == 1
    assert len(list(tmp_path.rglob("resonator_spectroscopy.png"))) == 1


def test_user_config_files_drive_the_run(store, tmp_path):
    device = tmp_path / "device_config.toml"
    device.write_text(
        textwrap.dedent(
            """
            [device]
            name = "lab-device"

            [device.resonator.all]
            attenuation = 10

            [device.resonator.q03]
            VNA_frequency = 6.5e9

            [device.qubit.all]
            attenuation = 12
            measure.acq_delay = 220e-9
            measure.pulse_duration = 2.5e-6
            measure.integration_time = 2.5e-6
            measure.pulse_amp = 0.03
            rxy.duration = 40e-9
            reset.duration = 450e-6

            [device.qubit.q03]
            VNA_f01_frequency = 4.9e9
            VNA_f12_frequency = 4.65e9
            """
        ),
        encoding="utf-8",
    )
    cluster = tmp_path / "cluster_config.json"
    generated = runtime.generate_cluster_config(
        ["q03"], runtime.load_config(runtime.DeviceConfigFile, device).device
    )
    cluster.write_text(generated.model_dump_json(exclude_unset=True), encoding="utf-8")
    node = tmp_path / "node_config.toml"
    node.write_text("[resonator_spectroscopy.all]\nreset.duration = 60e-6\n", encoding="utf-8")

    backend = make_backend(
        store,
        device_config=str(device),
        cluster_config=str(cluster),
        node_config=str(node),
        qubit_map={"A": "q03"},
        save_plot=False,
        data_dir=str(tmp_path / "out"),
    )
    try:
        _, resonator = execute(CheckResonatorSpectroscopy, backend, store, "A")
        execute(CheckQubitSpectroscopy, backend, store, "A")
        _, rabi = execute(CheckRabi, backend, store, "A")
        with pytest.raises(ValueError, match="not in the Tergite device config"):
            backend.run_node("resonator_spectroscopy", "0")
    finally:
        backend.disconnect()
    assert resonator.output_parameters["readout_frequency"].value == pytest.approx(6.5, abs=1e-3)
    assert rabi.output_parameters["pi_duration"].value == pytest.approx(40.0)
    # Without saved plots each figure carries only its Plotly JSON.
    assert resonator.figures[0].png_bytes is None


DEVICE_WITHOUT_RXY_DURATION = """
[device]
name = "lab-device"

[device.resonator.q03]
VNA_frequency = 6.5e9

[device.qubit.all]
measure.acq_delay = 220e-9
measure.pulse_duration = 2.5e-6
measure.integration_time = 2.5e-6
measure.pulse_amp = 0.03
reset.duration = 450e-6

[device.qubit.q03]
VNA_f01_frequency = 4.9e9
VNA_f12_frequency = 4.65e9
"""


@pytest.mark.parametrize(
    ("node_config", "expected_ns"),
    [
        # Nothing sets rxy.duration: the Rabi ran with Tergite's transmon default.
        ("", 20.0),
        # A node config override is what Tergite drives the pulses with.
        ("[rabi_oscillations.all]\nrxy.duration = 36e-9\n", 36.0),
    ],
)
def test_rabi_records_the_pulse_duration_it_ran_with(store, tmp_path, node_config, expected_ns):
    device = tmp_path / "device_config.toml"
    device.write_text(DEVICE_WITHOUT_RXY_DURATION, encoding="utf-8")
    node = tmp_path / "node_config.toml"
    node.write_text(node_config, encoding="utf-8")
    backend = make_backend(
        store,
        device_config=str(device),
        node_config=str(node),
        qubit_map={"A": "q03"},
        save_plot=False,
        data_dir=str(tmp_path / "out"),
    )
    try:
        execute(CheckResonatorSpectroscopy, backend, store, "A")
        execute(CheckQubitSpectroscopy, backend, store, "A")
        _, rabi = execute(CheckRabi, backend, store, "A")
        # The recorded duration drives the next node, which compiles with it.
        execute(CheckT1, backend, store, "A")
    finally:
        backend.disconnect()
    assert rabi.output_parameters["pi_duration"].value == pytest.approx(expected_ns)
    assert store.data["A"]["pi_duration"]["value"] == pytest.approx(expected_ns)


def test_the_qdash_factory_and_task_loader_run_real_tergite(store, tmp_path, monkeypatch):
    # Needs the QDash server next to tergite-tuner: a Python 3.13 QDash worker environment.
    factory = pytest.importorskip("qdash.workflow.backends.factory")
    loader = pytest.importorskip("qdash.workflow.calibtasks.loader")
    from qdash.common.config.loader import ConfigLoader
    from qdash.common.config.plugins import clear_cache
    from qdash.plugin_sdk import BaseTask

    app = tmp_path / "config" / "app"
    app.mkdir(parents=True)
    (app / "plugins.yaml").write_text(
        textwrap.dedent(
            f"""
            default_backend: tergite_emulator
            backends:
              tergite_emulator:
                adapter: "qdash_tergite_emulator.backend:TergiteEmulatorBackend"
                task_modules:
                  - qdash_tergite_emulator.tasks
                options:
                  data_dir: {str(tmp_path / "out")!r}
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(loader, "_loaded_backends", set())
    clear_cache()
    try:
        backend = factory.create_backend("tergite_emulator", {"chip_id": "emu"})
        assert isinstance(backend, TergiteEmulatorBackend)
        assert backend.options.data_dir == str(tmp_path / "out")
        backend.bind_calibration_data_provider(store)
        loader.ensure_backend_tasks_loaded("tergite_emulator")
        registered = BaseTask.registry["tergite_emulator"]
        resonator_hz, f01_hz = runtime.qubit_priors("q00")
        try:
            _, resonator = execute(registered["CheckResonatorSpectroscopy"], backend, store, "0")
            _, qubit = execute(registered["CheckQubitSpectroscopy"], backend, store, "0")
        finally:
            backend.disconnect()
    finally:
        clear_cache()
    assert resonator.output_parameters["readout_frequency"].value == pytest.approx(
        resonator_hz / 1e9, abs=1e-3
    )
    assert qubit.output_parameters["qubit_frequency"].value == pytest.approx(f01_hz / 1e9, abs=1e-3)
    assert_figure(qubit)
    assert list((tmp_path / "out").iterdir()) == []
