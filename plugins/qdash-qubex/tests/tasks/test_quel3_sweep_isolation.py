"""QuEL-3 sweep isolation: deploy only the swept target on its port, then restore."""

import copy
import logging
from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest
from qubex.backend.quel3.models import InstrumentConfiguration, InstrumentSpec
from test_check_resonator_qubit_mapping import FakeExperiment as MappingFakeExperiment
from test_check_resonator_qubit_mapping import _make_task as make_mapping_task
from typing_extensions import override

from qdash_qubex.tasks._runtime import batch_inputs
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    Quel3PortRestoreError,
    quel3_sweep_port_workaround,
)
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy
from qdash_qubex.tasks.cw.check_resonator_spectroscopy import (
    CheckResonatorSpectroscopy,
)

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any


def _spec(port: str, alias: str, role: str = "TRANSMITTER") -> InstrumentSpec:
    return InstrumentSpec(
        port_id=f"unit0:{port}",
        alias=alias,
        role=cast("Any", role),
        frequency_range_min_hz=4.0e9,
        frequency_range_max_hz=4.1e9,
    )


Q00_PORT = (_spec("tx_p01", "Q00"), _spec("tx_p01", "Q00-ef"), _spec("tx_p01", "Q00-CR"))
RQ_PORT = (
    _spec("trx_p00p01", "RQ00", "TRANSCEIVER"),
    _spec("trx_p00p01", "RQ01", "TRANSCEIVER"),
)
Q01_PORT = (_spec("tx_p02", "Q01"), _spec("tx_p02", "Q01-ef"))
LONE_PORT = (_spec("tx_p03", "Q02"),)
INSTRUMENTS = Q00_PORT + RQ_PORT + Q01_PORT + LONE_PORT


class FakeController:
    """Record deployments; optionally fail the deployment with a given index."""

    def __init__(self, fail_on_call: int | None = None) -> None:
        self.deployments: list[tuple[tuple[str, ...], bool]] = []
        self.fail_on_call = fail_on_call

    def get_instrument_configuration(self) -> InstrumentConfiguration:
        return InstrumentConfiguration(instruments=INSTRUMENTS)

    def deploy_instruments(
        self, *, configuration: InstrumentConfiguration, append: bool = True
    ) -> dict[str, Any]:
        self.deployments.append((tuple(s.alias for s in configuration.instruments), append))
        if self.fail_on_call == len(self.deployments):
            raise RuntimeError("restore failed")
        return {}


def _system_manager(controller: FakeController, backend_kind: str = "quel3") -> SimpleNamespace:
    return SimpleNamespace(backend_kind=backend_kind, backend_controller=controller)


def _quel3_exp(controller: FakeController) -> SimpleNamespace:
    return SimpleNamespace(system_manager=_system_manager(controller))


def test_isolates_target_during_body_and_restores_whole_port() -> None:
    controller = FakeController()
    deployed_during_body: list[tuple[tuple[str, ...], bool]] = []

    with quel3_sweep_port_workaround(_quel3_exp(controller), "Q00"):
        deployed_during_body.extend(controller.deployments)

    assert deployed_during_body == [(("Q00",), False)]
    assert controller.deployments == [
        (("Q00",), False),
        (("Q00", "Q00-ef", "Q00-CR"), False),
    ]


def test_body_exception_restores_port_and_propagates() -> None:
    controller = FakeController()

    def fail_inside_context() -> None:
        with quel3_sweep_port_workaround(_quel3_exp(controller), "RQ00"):
            raise ValueError("sweep failed")

    with pytest.raises(ValueError, match="sweep failed"):
        fail_inside_context()

    assert controller.deployments[-1] == (("RQ00", "RQ01"), False)


def test_restore_failure_after_body_exception_raises_port_restore_error(caplog) -> None:
    controller = FakeController(fail_on_call=2)

    def fail_inside_context() -> None:
        with quel3_sweep_port_workaround(_quel3_exp(controller), "Q00"):
            raise ValueError("sweep failed")

    # The sweep error must not hide an unrestored port from a batch that skips sweep errors.
    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(Quel3PortRestoreError, match="restore failed") as raised,
    ):
        fail_inside_context()

    assert "sweep failed" in str(raised.value)
    assert "Failed to restore QuEL-3 port unit0:tx_p01" in caplog.text


def test_restore_failure_keeps_an_interrupt_as_the_raised_error(caplog) -> None:
    controller = FakeController(fail_on_call=2)

    def interrupt_inside_context() -> None:
        with quel3_sweep_port_workaround(_quel3_exp(controller), "Q00"):
            raise KeyboardInterrupt

    with caplog.at_level(logging.ERROR), pytest.raises(KeyboardInterrupt):
        interrupt_inside_context()

    assert "Failed to restore QuEL-3 port unit0:tx_p01" in caplog.text


def test_restore_failure_after_successful_body_is_raised() -> None:
    controller = FakeController(fail_on_call=2)

    with (
        pytest.raises(Quel3PortRestoreError, match="restore failed"),
        quel3_sweep_port_workaround(_quel3_exp(controller), "Q00"),
    ):
        pass


def test_failed_isolation_still_attempts_restore() -> None:
    controller = FakeController(fail_on_call=1)

    with (
        pytest.raises(RuntimeError, match="restore failed"),
        quel3_sweep_port_workaround(_quel3_exp(controller), "Q00"),
    ):
        pytest.fail("body must not run when isolation fails")

    assert controller.deployments[-1] == (("Q00", "Q00-ef", "Q00-CR"), False)


@pytest.mark.parametrize(
    ("backend_kind", "target"),
    [("quel3", "Q02"), ("quel3", "Q99"), ("quel1", "Q00")],
    ids=["single-instrument-port", "missing-alias", "quel1"],
)
def test_no_deployment_when_isolation_is_unnecessary(backend_kind: str, target: str) -> None:
    controller = FakeController()
    exp = SimpleNamespace(system_manager=_system_manager(controller, backend_kind))
    ran = False

    with quel3_sweep_port_workaround(exp, target):
        ran = True

    assert ran
    assert controller.deployments == []


def test_dummy_experiment_without_system_manager_is_noop() -> None:
    ran = False

    with quel3_sweep_port_workaround(SimpleNamespace(), "Q00"):
        ran = True

    assert ran


def _record_sweeps(controller: FakeController, sweeps: list[Any]) -> Any:
    """Return a spectroscopy stub that records the deployments active during each call."""

    def sweep(*args: Any, **kwargs: Any) -> dict[str, Any]:
        sweeps.append((args, kwargs.get("target"), list(controller.deployments)))
        return {}

    return sweep


@pytest.mark.parametrize("batch", [False, True])
def test_qubit_spectroscopy_sweeps_with_isolated_drive_port(monkeypatch, batch: bool) -> None:
    task = CheckQubitSpectroscopy()
    task.run_parameters = copy.deepcopy(task.run_parameters)
    task.input_parameters["readout_frequency"].value = 6.0
    task.input_parameters["readout_amplitude"].value = 0.04
    controller = FakeController()
    sweeps: list[Any] = []
    exp = MagicMock(system_manager=_system_manager(controller))
    exp.qubit_spectroscopy.side_effect = _record_sweeps(controller, sweeps)
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "_recover_f01", lambda _exp, _qid, _label, result, **_kw: result)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, qid: f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, qid: "R" + f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    monkeypatch.setattr(
        task, "_modified_qubit_readout_frequencies", lambda *args, **kwargs: nullcontext()
    )
    backend = cast("QubexBackend", object())
    # A batch reads each qubit's stored calibration and its explicit sweep.
    stored = {
        "readout_frequency": {"value": 6.0, "unit": "GHz"},
        "readout_amplitude": {"value": 0.04, "unit": "a.u."},
    }
    monkeypatch.setattr(batch_inputs, "stored_calibration", lambda _backend, _qid: stored)
    task.run_parameters["frequency_range"].value = (4.0, 4.1, 0.01)

    if batch:
        task.batch_runner.run(backend, ["0", "1"])
    else:
        task.run(backend, "0")

    assert sweeps[0][2] == [(("Q00",), False)]
    expected: list[tuple[tuple[str, ...], bool]] = [
        (("Q00",), False),
        (("Q00", "Q00-ef", "Q00-CR"), False),
    ]
    if batch:
        assert sweeps[1][2][-1] == (("Q01",), False)
        expected += [(("Q01",), False), (("Q01", "Q01-ef"), False)]
    assert controller.deployments == expected


@pytest.mark.parametrize("batch", [False, True])
def test_resonator_spectroscopy_sweeps_with_isolated_readout_port(monkeypatch, batch: bool) -> None:
    task = CheckResonatorSpectroscopy()
    controller = FakeController()
    sweeps: list[Any] = []
    exp = MagicMock(system_manager=_system_manager(controller))
    exp.resonator_spectroscopy.side_effect = _record_sweeps(controller, sweeps)
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, qid: f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, qid: "R" + f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    monkeypatch.setattr(task, "_frequency_range", lambda _qid=None: [10.0, 10.1])

    if batch:
        task.batch_runner.run(MagicMock(), ["0", "1"])
    else:
        task.run(MagicMock(), "0")

    assert len(sweeps) == 1
    assert sweeps[0][2] == [(("RQ00",), False)]
    assert controller.deployments == [(("RQ00",), False), (("RQ00", "RQ01"), False)]


class Quel3MappingExperiment(MappingFakeExperiment):
    def __init__(self, controller: FakeController) -> None:
        super().__init__(qubit_labels=["Q00", "Q01"])
        self.system_manager = _system_manager(controller)
        self.controller = controller
        self.deployments_per_sweep: list[tuple[str, int]] = []

    @override
    def qubit_spectroscopy(self, target: str, **kwargs: Any) -> dict[str, Any]:
        self.deployments_per_sweep.append((target, len(self.controller.deployments)))
        return super().qubit_spectroscopy(target, **kwargs)


def test_mapping_isolates_each_qubit_once_across_candidates(monkeypatch) -> None:
    controller = FakeController()
    exp = Quel3MappingExperiment(controller)
    task, backend = make_mapping_task(monkeypatch, cast("MappingFakeExperiment", exp))

    task.run(backend, "0")

    assert controller.deployments == [
        (("Q00",), False),
        (("Q00", "Q00-ef", "Q00-CR"), False),
        (("Q01",), False),
        (("Q01", "Q01-ef"), False),
    ]
    candidates_per_qubit = len(exp.deployments_per_sweep) // 2
    assert candidates_per_qubit >= 2
    assert (
        exp.deployments_per_sweep
        == [("Q00", 1)] * candidates_per_qubit + [("Q01", 3)] * candidates_per_qubit
    )


def test_control_amplitude_sweeps_with_isolated_drive_port(monkeypatch) -> None:
    from test_check_control_amplitude import GOOD_FIT, _amplitude_task, _ScriptedExperiment

    controller = FakeController()
    sweeps: list[Any] = []

    class Quel3Experiment(_ScriptedExperiment):
        system_manager = _system_manager(controller)

        @override
        def measure_qubit_resonance(self, label: str, **kwargs: Any) -> dict[str, Any]:
            sweeps.append(list(controller.deployments))
            return super().measure_qubit_resonance(label, **kwargs)

    task = _amplitude_task(monkeypatch, Quel3Experiment([GOOD_FIT]))

    task.run(backend=cast("QubexBackend", object()), qid="0")

    # Only Q00 is deployed on its port during the sweep; the whole port comes back after.
    assert sweeps == [[(("Q00",), False)]]
    assert controller.deployments == [(("Q00",), False), (("Q00", "Q00-ef", "Q00-CR"), False)]
