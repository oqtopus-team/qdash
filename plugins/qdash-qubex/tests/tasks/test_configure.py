"""Configuration tasks preserve readout isolation and select usable EF channels."""

import concurrent.futures
import math
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.workflow.calibtasks.instances import generate_task_instances
from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._runtime.quel3_workarounds import Quel3HardwareStateError
from qdash_qubex.tasks._runtime.validation import require_ef_configuration
from qdash_qubex.tasks.box_setup.configure import (
    BatchConfigurationError,
    Configure,
    ConfigureEF,
)
from qdash_qubex.tasks.box_setup.configure_all import ConfigureAll
from qdash_qubex.tasks.box_setup.readout_configure import ReadoutConfigure


class ConfigurationExperiment:
    def __init__(self, *, ef_available: bool = True) -> None:
        self.ctx = SimpleNamespace(
            _configuration_mode="ge-cr-cr",
            resolve_ge_label=lambda label: f"{label}_ge",
            resolve_ef_label=lambda label: f"{label}-ef",
        )
        self.chip_id = "chip"
        self.config_path = "/config"
        self.params_path = "/params"
        self.box_ids = ["box-1"]
        self.calib_note = MagicMock()
        self.ef_available = ef_available
        self.system_manager = MagicMock()
        self.system_manager.load.side_effect = self._load
        self.targets: dict[str, Any] = {}
        for label, port_id in [("R00", "read:0"), ("R01", "read:0"), ("R04", "read:1")]:
            self.targets[label] = SimpleNamespace(
                label=label,
                qubit=f"Q{label[1:]}",
                channel=SimpleNamespace(port=SimpleNamespace(id=port_id, box_id="box-1")),
            )
        self.experiment_system = SimpleNamespace(
            read_out_targets=list(self.targets.values()), gen_targets=self.targets
        )
        self.targets["Q00_ge"] = SimpleNamespace(
            label="Q00_ge",
            qubit="Q00",
            channel=SimpleNamespace(id="ctrl:0", port=SimpleNamespace(box_id="box-1")),
        )

    @property
    def configuration_mode(self) -> str:
        return str(self.ctx._configuration_mode)

    def _load(self, **kwargs: Any) -> None:
        self.targets.pop("Q00-ef", None)
        if self.ef_available and kwargs["configuration_mode"] in ("ge-ef-cr", "ge-ef-fh"):
            self.targets["Q00-ef"] = SimpleNamespace(
                label="Q00-ef",
                qubit="Q00",
                channel=SimpleNamespace(id="ctrl:1", port=SimpleNamespace(box_id="box-1")),
            )

    def get_qubit_label(self, qid: int) -> str:
        return f"Q{qid:02d}"

    def get_resonator_label(self, qid: int) -> str:
        return f"R{qid:02d}"


def _backend(exp: Any) -> QubexBackend:
    backend = QubexBackend({})
    backend._exp = exp
    return backend


@pytest.mark.parametrize("initial_mode", ["ge-cr-cr", "ge-ef-fh"])
@pytest.mark.parametrize("old_snapshot", [False, True])
def test_configure_ef_then_configure_uses_cr_mode_and_preserves_readout_isolation(
    initial_mode: str, old_snapshot: bool
) -> None:
    exp = ConfigurationExperiment()
    exp.ctx._configuration_mode = initial_mode
    backend = _backend(exp)
    task = generate_task_instances(["ConfigureEF"], {"ConfigureEF": {}}, "qubex")["ConfigureEF"]

    result = task.run(backend, "0")
    require_ef_configuration(cast("Any", exp), "Q00")
    configure = Configure()
    if old_snapshot:
        configure.run_parameters.clear()
    configure.run(backend, "0")

    assert result.raw_result is None
    assert exp.configuration_mode == initial_mode
    assert backend.config == {}
    assert exp.system_manager.load.call_count == 2
    for call, mode in zip(
        exp.system_manager.load.call_args_list, ["ge-ef-cr", "ge-cr-cr"], strict=True
    ):
        assert call.kwargs == {
            "chip_id": "chip",
            "config_dir": "/config",
            "params_dir": "/params",
            "targets_to_exclude": ["R01"],
            "configuration_mode": mode,
        }
    exp.system_manager.push.assert_called_with(
        box_ids=["box-1"],
        confirm=False,
        parallel=False,
        target_labels=["Q00_ge", "R00"],
    )
    exp.calib_note.save.assert_not_called()


def test_configure_can_explicitly_restore_cr_mode() -> None:
    exp = ConfigurationExperiment()
    backend = _backend(exp)
    ConfigureEF().run(backend, "0")
    task = Configure({"run_parameters": {"configuration_mode": {"value": "ge-cr-cr"}}})

    task.run(backend, "0")

    assert exp.configuration_mode == "ge-cr-cr"
    assert backend.config == {}
    assert "Q00-ef" not in exp.targets


@pytest.mark.parametrize("old_snapshot", [False, True])
def test_configure_uses_cr_mode_by_default(old_snapshot: bool) -> None:
    exp = ConfigurationExperiment()
    exp.ctx._configuration_mode = "ge-ef-fh"
    task = Configure()
    if old_snapshot:
        task.run_parameters.clear()

    task.run(_backend(exp), "0")

    assert exp.system_manager.load.call_args.kwargs["configuration_mode"] == "ge-cr-cr"


@pytest.mark.parametrize("task_type", [Configure, ConfigureEF])
def test_unsupported_mode_is_rejected_before_loading(task_type: type[Configure]) -> None:
    exp = ConfigurationExperiment()
    task = task_type({"run_parameters": {"configuration_mode": {"value": "invalid"}}})

    with pytest.raises(ValueError, match="configuration_mode"):
        task.run(_backend(exp), "0")

    exp.system_manager.load.assert_not_called()
    exp.system_manager.push.assert_not_called()


def test_configure_ef_rejects_cr_only_mode() -> None:
    task = ConfigureEF({"run_parameters": {"configuration_mode": {"value": "ge-cr-cr"}}})
    with pytest.raises(ValueError, match="ConfigureEF requires"):
        task.run(_backend(ConfigurationExperiment()), "0")


@pytest.mark.parametrize("task_type", [Configure, ConfigureEF])
@pytest.mark.parametrize("mode", ["ge-ef-cr", "ge-ef-fh"])
def test_configuration_does_not_require_ef_measurement_channels(
    task_type: type[Configure], mode: str
) -> None:
    exp = ConfigurationExperiment(ef_available=False)
    backend = _backend(exp)
    task = task_type({"run_parameters": {"configuration_mode": {"value": mode}}})

    task.run(backend, "0")

    assert exp.system_manager.load.call_args.kwargs["configuration_mode"] == mode
    exp.system_manager.push.assert_called_once_with(
        box_ids=["box-1"],
        confirm=False,
        parallel=False,
        target_labels=["Q00_ge", "R00"],
    )
    exp.calib_note.save.assert_not_called()
    assert exp.configuration_mode == "ge-cr-cr"


def test_push_failure_does_not_save_calibration() -> None:
    exp = ConfigurationExperiment()
    backend = _backend(exp)
    exp.system_manager.push.side_effect = RuntimeError("push failed")

    with pytest.raises(RuntimeError, match="push failed"):
        ConfigureEF().run(backend, "0")

    assert exp.configuration_mode == "ge-cr-cr"
    assert "configuration_mode" not in backend.config
    exp.calib_note.save.assert_not_called()


@pytest.mark.parametrize("old_snapshot", [False, True])
def test_configure_all_applies_requested_or_default_configuration_mode(
    old_snapshot: bool,
) -> None:
    task = ConfigureAll()
    task.run_parameters["mux_ids"].value = [7]
    expected_mode = "ge-cr-cr" if old_snapshot else "ge-ef-fh"
    if old_snapshot:
        task.run_parameters.pop("configuration_mode")
    else:
        task.run_parameters["configuration_mode"].value = expected_mode
    backend = MagicMock()
    backend.config = {
        "chip_id": "chip",
        "config_dir": "/config",
        "params_dir": "/params",
    }
    backend.ensure_mux_mapping_compatible.return_value = MuxMapping.legacy()
    exp = MagicMock()
    exp.chip_id = "chip"
    exp.config_path = "/config"
    exp.params_path = "/params"
    exp.box_ids = ["box-7"]
    exp.targets = {"Q28": MagicMock(), "RQ28": MagicMock()}

    with patch("qubex.Experiment", return_value=exp) as experiment:
        result = task.run(cast("Any", backend), "")

    experiment.assert_called_once_with(
        chip_id="chip",
        muxes=[7],
        config_dir="/config",
        params_dir="/params",
        configuration_mode=expected_mode,
    )
    exp.system_manager.load.assert_called_once_with(
        chip_id="chip",
        config_dir="/config",
        params_dir="/params",
        configuration_mode=expected_mode,
    )
    exp.system_manager.push.assert_called_once_with(
        box_ids=["box-7"],
        confirm=False,
        parallel=False,
        target_labels=["Q28", "RQ28"],
    )
    assert result.raw_result == {"mux_ids": [7], "box_ids": ["box-7"]}


def test_configure_all_rejects_invalid_configuration_mode_before_connecting() -> None:
    task = ConfigureAll()
    task.run_parameters["configuration_mode"].value = "invalid"
    backend = MagicMock()
    backend.config = {"chip_id": "chip"}

    with (
        patch("qubex.Experiment") as experiment,
        pytest.raises(ValueError, match="Unsupported configuration_mode"),
    ):
        task.run(cast("Any", backend), "")

    experiment.assert_not_called()


@pytest.mark.parametrize("qubits", [[0], [0.0], ["0"]])
def test_readout_configure_accepts_integral_qubit_ids(qubits: list[Any]) -> None:
    exp = ConfigurationExperiment()
    resonators = [
        SimpleNamespace(qubit="Q00", frequency=10.0),
        SimpleNamespace(qubit="Q01", frequency=10.1),
    ]
    system = SimpleNamespace(resonators=resonators)
    cast("Any", exp).config_loader = SimpleNamespace(get_experiment_system=lambda **_kw: system)
    task = ReadoutConfigure()
    task.run_parameters["qubits"].value = qubits

    task.run(_backend(exp), "")

    assert resonators[0].frequency == 10.0
    assert math.isnan(resonators[1].frequency)
    exp.system_manager.set_experiment_system.assert_called_once_with(system)
    exp.system_manager.push.assert_called_once_with(["box-1"], confirm=False)


def test_a_batch_loads_and_pushes_its_qubits_once() -> None:
    exp = ConfigurationExperiment()
    exp.targets["Q04_ge"] = SimpleNamespace(
        label="Q04_ge",
        qubit="Q04",
        channel=SimpleNamespace(id="ctrl:4", port=SimpleNamespace(box_id="box-1")),
    )

    result = Configure().batch_runner.run(_backend(exp), ["0", "4"])

    assert result.raw_result is None
    exp.system_manager.load.assert_called_once_with(
        chip_id="chip",
        config_dir="/config",
        params_dir="/params",
        targets_to_exclude=["R01"],
        configuration_mode="ge-cr-cr",
    )
    exp.system_manager.push.assert_called_once_with(
        box_ids=["box-1"],
        confirm=False,
        parallel=False,
        target_labels=["Q00_ge", "Q04_ge", "R00", "R04"],
    )
    assert exp.calib_note.save.call_count == 1


def test_a_batch_keeps_the_resonators_it_configures_on_a_shared_port() -> None:
    exp = ConfigurationExperiment()

    Configure().batch_runner.run(_backend(exp), ["0", "1"])

    assert exp.system_manager.load.call_args.kwargs["targets_to_exclude"] == []


def test_a_configure_ef_batch_rejects_a_cr_only_mode_before_loading() -> None:
    exp = ConfigurationExperiment()
    task = ConfigureEF({"run_parameters": {"configuration_mode": {"value": "ge-cr-cr"}}})

    with pytest.raises(ValueError, match="ConfigureEF requires"):
        task.batch_runner.run(_backend(exp), ["0", "4"])

    exp.system_manager.load.assert_not_called()


def test_a_configure_ef_batch_loads_the_ef_layout() -> None:
    exp = ConfigurationExperiment()

    ConfigureEF().batch_runner.run(_backend(exp), ["0"])

    assert exp.system_manager.load.call_args.kwargs["configuration_mode"] == "ge-ef-cr"
    assert "Q00-ef" in exp.system_manager.push.call_args.kwargs["target_labels"]


def test_an_unknown_outcome_while_configuring_a_batch_aborts_it() -> None:
    class Quel3ExecutionOutcomeUnknown(RuntimeError):
        pass

    exp = ConfigurationExperiment()
    exp.system_manager.push.side_effect = Quel3ExecutionOutcomeUnknown("trigger state unknown")

    with pytest.raises(Quel3HardwareStateError):
        Configure().batch_runner.run(_backend(exp), ["0", "4"])

    exp.calib_note.save.assert_not_called()


@pytest.mark.parametrize("task_type", [Configure, ConfigureEF])
@pytest.mark.parametrize("failing", ["load", "push"])
def test_a_failed_joint_configuration_is_never_retried_mux_by_mux(
    task_type: type[Configure], failing: str
) -> None:
    # Qubex builds a new controller on every load, so configuring each MUX again
    # would leave only the last one deployed.
    exp = ConfigurationExperiment()
    getattr(exp.system_manager, failing).side_effect = TimeoutError("joint push failed")

    with pytest.raises(BatchConfigurationError, match="joint push failed") as raised:
        task_type().batch_runner.run(_backend(exp), ["0", "4"])

    assert aborts_batch_retry(raised.value)
    assert isinstance(raised.value.__cause__, TimeoutError)
    exp.calib_note.save.assert_not_called()


def test_a_cancelled_joint_configuration_stays_a_cancellation() -> None:
    exp = ConfigurationExperiment()
    exp.system_manager.push.side_effect = concurrent.futures.CancelledError()

    with pytest.raises(concurrent.futures.CancelledError):
        Configure().batch_runner.run(_backend(exp), ["0", "4"])


@pytest.mark.parametrize("task_type", [Configure, ConfigureEF])
def test_a_chunk_target_that_cannot_be_found_fails_the_joint_configuration(
    task_type: type[Configure],
) -> None:
    # R08 is missing, so finding the chunk's targets fails before any load; a retry
    # MUX by MUX would still configure only the last MUX.
    exp = ConfigurationExperiment()

    with pytest.raises(BatchConfigurationError, match="R08") as raised:
        task_type().batch_runner.run(_backend(exp), ["0", "4", "8"])

    assert aborts_batch_retry(raised.value)
    assert isinstance(raised.value.__cause__, KeyError)
    exp.system_manager.load.assert_not_called()
    exp.calib_note.save.assert_not_called()


def test_a_note_that_cannot_be_written_after_the_push_is_never_retried() -> None:
    exp = ConfigurationExperiment()
    exp.calib_note.save.side_effect = OSError(28, "No space left on device")

    with pytest.raises(BatchConfigurationError) as raised:
        Configure().batch_runner.run(_backend(exp), ["0", "4"])

    assert aborts_batch_retry(raised.value)
    assert isinstance(raised.value.__cause__, OSError)
    exp.system_manager.push.assert_called_once()
