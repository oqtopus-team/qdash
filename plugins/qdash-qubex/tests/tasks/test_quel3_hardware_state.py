"""QuEL-3 errors that leave the hardware state unknown abort instead of failing one qubit."""

from __future__ import annotations

import asyncio
import concurrent.futures
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from qubex.backend.quel3.managers.session_workarounds import Quel3ExecutionOutcomeUnknown
from test_check_qubit_spectroscopy_recovery import (
    _estimate_unknown_figures_as_missed,
    _fails_on_retry,
    _install,
    _three_qubit_batch,
)
from test_multiplexed_cw import (
    MUX_LABELS,
    _multi_mux_experiment,
    _multi_mux_scan,
)

from qdash.workflow.service._internal.call_runner import aborts_batch_retry
from qdash_qubex.tasks._multiplexed.sweep import centered_readout_group
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    Quel3HardwareStateError,
    Quel3PortRestoreError,
    guard_quel3_execution,
    managed_sweep_configuration,
)

if TYPE_CHECKING:
    from collections.abc import Generator

RESTORE_MESSAGE = "Could not restore instrument configuration."


def _outcome_unknown() -> Quel3ExecutionOutcomeUnknown:
    return Quel3ExecutionOutcomeUnknown(
        "trigger dispatched", session_token="token-1", cause=TimeoutError("no reply")
    )


class RestoreFailingManager:
    """A Qubex system manager whose sweep configuration cannot be restored."""

    def __init__(self, *, restore_fails: bool = True) -> None:
        self.restore_fails = restore_fails
        self.events: list[str] = []

    @contextmanager
    def modified_sweep_configuration(self, configuration: Any) -> Generator[None, None, None]:
        self.events.append(f"enter {configuration}")
        try:
            yield
        finally:
            self.events.append(f"exit {configuration}")
            if self.restore_fails:
                raise RuntimeError(RESTORE_MESSAGE)

    def plan_frequency_sweep(self, target: str, frequencies: Any) -> tuple[SimpleNamespace, ...]:
        return (SimpleNamespace(configuration=target),)


def test_port_restore_error_is_a_fatal_hardware_state_error() -> None:
    error = Quel3PortRestoreError("port")

    assert isinstance(error, Quel3HardwareStateError)
    assert error.abort_batch_retry is True
    assert aborts_batch_retry(ExceptionGroup("batch", [error]))


def test_a_failed_restore_after_a_clean_sweep_aborts() -> None:
    manager = RestoreFailingManager()

    with (
        pytest.raises(Quel3PortRestoreError, match=RESTORE_MESSAGE) as raised,
        managed_sweep_configuration(manager, "cfg", context="a test sweep"),
    ):
        pass

    assert isinstance(raised.value.__cause__, RuntimeError)
    assert aborts_batch_retry(raised.value)
    assert manager.events == ["enter cfg", "exit cfg"]


def test_a_failed_restore_after_a_failed_sweep_reports_both() -> None:
    def sweep() -> None:
        with managed_sweep_configuration(RestoreFailingManager(), "cfg"):
            raise ValueError("fit exploded")

    with pytest.raises(Quel3PortRestoreError, match="sweep error: fit exploded"):
        sweep()


def test_an_interrupt_stays_the_error_raised_when_the_restore_fails() -> None:
    def sweep() -> None:
        with managed_sweep_configuration(RestoreFailingManager(), "cfg"):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        sweep()


def test_a_restored_sweep_keeps_its_own_error() -> None:
    manager = RestoreFailingManager(restore_fails=False)

    def sweep() -> None:
        with managed_sweep_configuration(manager, "cfg"):
            raise ValueError("fit exploded")

    with pytest.raises(ValueError, match="fit exploded"):
        sweep()
    assert manager.events == ["enter cfg", "exit cfg"]


def test_centering_a_readout_group_that_cannot_be_restored_aborts() -> None:
    exp = SimpleNamespace(ctx=SimpleNamespace(system_manager=RestoreFailingManager()))

    with (
        pytest.raises(Quel3PortRestoreError, match=RESTORE_MESSAGE) as raised,
        centered_readout_group(exp, ["RQ00", "RQ03"], 10.2),
    ):
        pass

    assert raised.value.abort_batch_retry is True


def test_an_unknown_execution_outcome_becomes_a_hardware_state_error() -> None:
    with (
        pytest.raises(Quel3HardwareStateError, match="outcome unknown during a test") as raised,
        guard_quel3_execution("a test"),
    ):
        raise _outcome_unknown()

    assert isinstance(raised.value.__cause__, Quel3ExecutionOutcomeUnknown)
    assert aborts_batch_retry(raised.value)


def test_the_execution_guard_leaves_other_errors_alone() -> None:
    with pytest.raises(ValueError, match="plain"), guard_quel3_execution("a test"):
        raise ValueError("plain")


def test_a_multi_mux_scan_of_unknown_outcome_aborts_the_whole_batch() -> None:
    exp = _multi_mux_experiment()

    def execute(**_kwargs: Any) -> Any:
        raise _outcome_unknown()

    exp.ctx.measurement.execute = execute

    with pytest.raises(Quel3HardwareStateError) as raised:
        _multi_mux_scan(exp, MUX_LABELS)

    # Core reads the flag and neither retries the MUXes one by one nor goes on.
    assert aborts_batch_retry(raised.value)
    entered = [name for event, name in exp.ctx.system_manager.events if event == "enter"]
    exited = [name for event, name in exp.ctx.system_manager.events if event == "exit"]
    assert sorted(entered) == sorted(exited)


class CancelledRun(Exception):
    """Named like ``prefect.exceptions.CancelledRun``, which is matched by name."""


@pytest.mark.parametrize(
    ("make_error", "expected"),
    [
        # The sequential batch translates an unknown outcome at the measurement.
        (_outcome_unknown, Quel3HardwareStateError),
        (lambda: Quel3HardwareStateError("hardware unknown"), Quel3HardwareStateError),
        (lambda: concurrent.futures.CancelledError("cancelled"), concurrent.futures.CancelledError),
        (lambda: CancelledRun("run cancelled"), CancelledRun),
        (asyncio.CancelledError, asyncio.CancelledError),
    ],
    ids=[
        "outcome-unknown",
        "hardware-state",
        "futures-cancelled",
        "prefect-cancelled-run",
        "asyncio-cancelled",
    ],
)
def test_recovery_propagates_errors_that_end_the_batch(
    monkeypatch, make_error: Any, expected: type[BaseException]
) -> None:
    sweeps = _install(monkeypatch, lambda sweep: 0.0 if sweep.label == "Q01" else 4.2)
    sweeps.replacements["Q01"] = _fails_on_retry(make_error())
    _estimate_unknown_figures_as_missed(monkeypatch, sweeps)
    task, backend = _three_qubit_batch(monkeypatch, sweeps)

    with pytest.raises(expected):
        task.batch_run(backend, ["0", "1", "2"])

    # Q01's first retry raised; Q02 was never measured on the untrusted hardware.
    assert [call.label for call in sweeps.calls] == ["Q00", "Q01", "Q01"]
    assert "1" not in task._qubit_errors
