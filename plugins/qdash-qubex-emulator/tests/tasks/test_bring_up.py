"""QubexEmulatorBringUp publishes the simulator's device parameters."""

from __future__ import annotations

import pytest

from qdash_qubex_emulator.backend import QubexEmulatorBackend
from qdash_qubex_emulator.tasks.bring_up import QubexEmulatorBringUp


def test_bring_up_publishes_the_simulated_device_parameters() -> None:
    task = QubexEmulatorBringUp()
    backend = QubexEmulatorBackend({})
    exp = backend.get_instance()
    label = exp.get_qubit_label(1)
    declared = {name: model.value for name, model in task.output_parameters.items()}

    run_result = task.run(backend, "1")
    result = task.postprocess(backend, qid="1", run_result=run_result)

    outputs = result.output_parameters
    assert outputs["qubit_frequency"].value == pytest.approx(exp.get_target(label).frequency)
    assert outputs["resonator_frequency"].value == pytest.approx(
        exp.get_target(exp.get_resonator_label(1)).frequency
    )
    assert outputs["readout_frequency"].value == outputs["resonator_frequency"].value
    assert outputs["readout_amplitude"].value == pytest.approx(
        exp.control_params.get_readout_amplitude(label)
    )
    assert outputs["control_amplitude"].value == pytest.approx(
        exp.control_params.get_control_amplitude(label)
    )
    assert len(result.figures) == 1
    assert {name: model.value for name, model in task.output_parameters.items()} == declared
    assert {name: spec.unit for name, spec in QubexEmulatorBringUp.output_spec.items()} == {
        "qubit_frequency": "GHz",
        "resonator_frequency": "GHz",
        "readout_frequency": "GHz",
        "readout_amplitude": "a.u.",
        "control_amplitude": "a.u.",
    }


def test_bring_up_refuses_a_hardware_experiment() -> None:
    class HardwareBackend:
        def get_instance(self) -> object:
            return object()

    with pytest.raises(RuntimeError, match="only runs on the qubex_emulator backend"):
        QubexEmulatorBringUp().run(HardwareBackend(), "0")  # ty: ignore[invalid-argument-type]
