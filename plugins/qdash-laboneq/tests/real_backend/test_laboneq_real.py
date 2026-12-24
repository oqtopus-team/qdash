"""The plugin on real LabOne Q: emulation end to end, and an opt-in hardware smoke test.

These tests need the ``backend`` extra (``laboneq`` and ``laboneq-applications``) and are
skipped without it, so the default suite and CI never run them. The emulation tests use the
default runtime with no doubles: ``DeviceSetup.from_descriptor`` reads the example descriptor,
``laboneq.serializers`` loads the example QPU, and every task's experiment is built by
laboneq-applications, compiled, and run with ``Session.connect(do_emulation=True)``.

The hardware smoke test also needs ``QDASH_LABONEQ_HARDWARE_CONFIG``: the path of a YAML file
holding the backend options of a real setup (``mode: hardware``). It runs resonator
spectroscopy only, which reads out without driving the qubit, unless
``QDASH_LABONEQ_HARDWARE_TASKS=all`` asks for the whole tune-up.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml
from helpers import backend_options, execute

from qdash_laboneq.backend import LabOneQBackend
from qdash_laboneq.backend.replay import QUBIT_OFFSET_HZ, RESONATOR_OFFSET_HZ
from qdash_laboneq.tasks.one_qubit_coarse import CheckResonatorSpectroscopy
from qdash_laboneq.tasks.registry import ALL_TASKS

pytest.importorskip("laboneq")
pytest.importorskip("laboneq_applications")

pytestmark = pytest.mark.real_backend

HARDWARE_CONFIG = os.environ.get("QDASH_LABONEQ_HARDWARE_CONFIG")


def test_every_task_runs_the_native_experiment_in_emulation() -> None:
    backend = LabOneQBackend({"chip_id": "demo", "backend_options": backend_options("emulation")})
    try:
        outputs: dict[str, dict[str, float]] = {}
        for task_cls in ALL_TASKS:
            run, raw, post = execute(task_cls(), backend)
            assert post.validation_error is None, (task_cls.name, post.validation_error)
            assert [w.code for w in post.warnings] == ["emulated_data"]
            assert run.raw_result.origin == "emulation_synthetic"
            assert run.raw_result.metadata["emulator_placeholder"] is True
            assert raw[0].source_type.endswith(".emulation_synthetic")
            outputs[task_cls.name] = {k: v.value for k, v in post.output_parameters.items()}
        assert "laboneq " in backend.version()
    finally:
        backend.disconnect()
    assert outputs["CheckResonatorSpectroscopy"]["readout_frequency"] == pytest.approx(
        (7.1e9 + RESONATOR_OFFSET_HZ) / 1e9, abs=5e-5
    )
    assert outputs["CheckQubitSpectroscopy"]["qubit_frequency"] == pytest.approx(
        (5.0e9 + QUBIT_OFFSET_HZ) / 1e9, abs=5e-5
    )
    assert outputs["CheckT1"]["t1"] == pytest.approx(40, rel=0.1)


def test_an_export_round_trips_through_laboneq_serializers(tmp_path: Path) -> None:
    backend = LabOneQBackend(
        {
            "chip_id": "demo",
            "backend_options": backend_options("emulation", export_dir=str(tmp_path / "exports")),
        }
    )
    exporter = backend.create_params_updater()
    assert exporter is not None
    changed = exporter.update("0", {"t1": {"value": 37.5, "unit": "μs"}})
    assert changed == {str(exporter.current_path)}
    [entry] = [json.loads(line) for line in exporter.audit_path.read_text().splitlines()]
    assert entry["native_verified"] is True

    from laboneq import serializers

    qpu = serializers.load(exporter.current_path)
    assert qpu.quantum_elements[0].parameters.ge_T1 == pytest.approx(37.5e-6)


@pytest.mark.hardware
@pytest.mark.skipif(HARDWARE_CONFIG is None, reason="QDASH_LABONEQ_HARDWARE_CONFIG is not set")
def test_hardware_smoke() -> None:
    options = yaml.safe_load(Path(str(HARDWARE_CONFIG)).read_text(encoding="utf-8"))
    assert options.get("mode") == "hardware", "the smoke test only runs in hardware mode"
    backend = LabOneQBackend({"chip_id": "smoke", "backend_options": options})
    tasks = (
        ALL_TASKS
        if os.environ.get("QDASH_LABONEQ_HARDWARE_TASKS") == "all"
        else (CheckResonatorSpectroscopy,)
    )
    qid = os.environ.get("QDASH_LABONEQ_HARDWARE_QID", "0")
    try:
        for task_cls in tasks:
            run, raw, post = execute(task_cls(), backend, qid=qid)
            assert run.raw_result.origin == "hardware"
            assert run.raw_result.is_measured
            assert raw[0].source_type.endswith(".hardware")
            assert post.warnings == [] or "emulated_data" not in {w.code for w in post.warnings}
            print(task_cls.name, post.validation_error, post.output_parameters)
    finally:
        backend.disconnect()
