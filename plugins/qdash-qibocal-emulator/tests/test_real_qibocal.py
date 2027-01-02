"""The four tasks on real Qibocal and the built-in emulator; skipped without Qibocal.

Run in an environment where qibocal and qibolab are installed alongside QDash, as the
README describes.
"""

from __future__ import annotations

import pytest

from qdash_qibocal_emulator.backend import QibocalEmulatorBackend, QibocalEmulatorOptions
from qdash_qibocal_emulator.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckResonatorSpectroscopy,
    CheckT1,
)

update = pytest.importorskip("qibocal.update")
qibolab = pytest.importorskip("qibolab")

pytestmark = pytest.mark.real_backend

CHAIN = (CheckResonatorSpectroscopy, CheckQubitSpectroscopy, CheckRabi, CheckT1)


@pytest.fixture(autouse=True)
def no_platform_folders(monkeypatch):
    monkeypatch.delenv("QIBOLAB_PLATFORMS", raising=False)


def run_chain(qid, store):
    backend = QibocalEmulatorBackend({"chip_id": "emu"})
    backend.bind_calibration_data_provider(store)
    results = {}
    try:
        for task_class in CHAIN:
            task = task_class()
            task.resolve_inputs(backend, qid)
            task.prepare_run(backend, qid)
            run_result = task.run(backend, qid)
            result = task.postprocess(backend, qid, run_result)
            assert result.validation_error is None, (task_class.name, result.validation_error)
            store.publish(qid, result.output_parameters)
            results[task_class.name] = result
    finally:
        backend.disconnect()
    return results


@pytest.mark.parametrize("qid", ["0", "7", "15"])
def test_the_chain_recovers_the_emulator_ground_truth(qid, store):
    from qdash_qibocal_emulator.backend.emulator import emulator_truths

    truth = emulator_truths()[int(qid)]
    results = run_chain(qid, store)
    outputs = {
        name: output.value
        for result in results.values()
        for name, output in result.output_parameters.items()
    }
    assert outputs["readout_frequency"] == pytest.approx(truth.resonator_frequency / 1e9, abs=2e-4)
    assert outputs["qubit_frequency"] == pytest.approx(truth.qubit_frequency / 1e9, abs=5e-4)
    assert outputs["pi_amplitude"] == pytest.approx(truth.pi_amplitude, abs=0.01)
    assert outputs["t1"] == pytest.approx(truth.t1_ns / 1e3, rel=0.1)
    for result in results.values():
        assert [trace.name for trace in result.figures[0].data] == ["signal", "fit"]


def test_the_default_platform_falls_back_to_the_built_in_emulator(tmp_path, monkeypatch):
    from qdash_qibocal_emulator.backend.emulator import PLATFORM_NAME
    from qdash_qibocal_emulator.backend.runtime import load_platform

    monkeypatch.setenv("QIBOLAB_PLATFORMS", str(tmp_path))
    platform = load_platform(QibocalEmulatorOptions())
    assert platform.name == PLATFORM_NAME
    assert len(platform.qubits) == 16


def write_platform(folder, body):
    folder.mkdir()
    (folder / "platform.py").write_text(body)


@pytest.mark.parametrize("via", ["runcard", "env"])
def test_a_broken_external_emulator_platform_raises_instead_of_falling_back(
    tmp_path, monkeypatch, via
):
    from qdash_qibocal_emulator.backend.runtime import load_platform

    write_platform(
        tmp_path / "emulator",
        "def create():\n    raise RuntimeError('broken external emulator')\n",
    )
    if via == "env":
        monkeypatch.setenv("QIBOLAB_PLATFORMS", str(tmp_path))
        options = QibocalEmulatorOptions()
    else:
        options = QibocalEmulatorOptions(runcard=str(tmp_path))
    with pytest.raises(RuntimeError, match="broken external emulator"):
        load_platform(options)


def test_an_external_emulator_platform_replaces_the_built_in_one(tmp_path):
    from qdash_qibocal_emulator.backend.runtime import load_platform

    write_platform(
        tmp_path / "emulator",
        "from qibolab import create_platform\n\n"
        "def create():\n    return create_platform('dummy')\n",
    )
    platform = load_platform(QibocalEmulatorOptions(runcard=str(tmp_path)))
    assert platform.name == qibolab.create_platform("dummy").name


def test_other_platform_names_do_not_fall_back(tmp_path):
    from qdash_qibocal_emulator.backend.runtime import load_platform

    with pytest.raises((RuntimeError, ValueError)):
        load_platform(QibocalEmulatorOptions(platform="missing", runcard=str(tmp_path)))
    assert (
        load_platform(QibocalEmulatorOptions(platform="dummy")).name
        == qibolab.create_platform("dummy").name
    )


def test_qibocal_updates_apply_to_the_emulator():
    from qdash_qibocal_emulator.backend.runtime import open_executor_session

    session = open_executor_session(QibocalEmulatorOptions())
    platform = session.platform
    try:
        update.readout_frequency(7.1e9, platform, 0)
        update.drive_frequency(5.1e9, platform, 0)
        update.drive_amplitude(0.25, False, platform, 0)
        update.drive_duration(48.0, False, platform, 0)
        update.readout_amplitude(0.05, platform, 0)
        session.apply_parameters(0, {"pi_amplitude": 0.24, "readout_frequency": 7.05e9})
        [(_, rx)] = platform.natives.single_qubit[0].RX
        [(_, mz)] = platform.natives.single_qubit[0].MZ
        assert rx.amplitude == 0.24
        assert rx.duration == 48.0
        assert mz.probe.amplitude == 0.05
        assert platform.config(platform.qubits[0].probe).frequency == 7.05e9
        assert platform.config(platform.qubits[0].drive).frequency == 5.1e9
    finally:
        session.close()


def test_mux_workers_open_sessions_and_run_protocols_in_parallel():
    # A run that measures MUXes in parallel uses worker threads, and each worker connects its own
    # backend; Qibolab's Platform registers signal handlers when it is built.
    from concurrent.futures import ThreadPoolExecutor

    from conftest import CalibrationStore

    from qdash_qibocal_emulator.backend.runtime import open_executor_session

    def open_session(_: int) -> str:
        session = open_executor_session(QibocalEmulatorOptions())
        try:
            return str(session.platform.name)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert len(set(pool.map(open_session, range(8)))) == 1

    # One qubit of each MUX of the built-in emulator, calibrated concurrently end to end.
    with ThreadPoolExecutor(max_workers=4) as pool:
        chains = list(
            pool.map(lambda qid: run_chain(qid, CalibrationStore()), ["0", "4", "8", "12"])
        )
    for results in chains:
        assert list(results) == [task.name for task in CHAIN]
