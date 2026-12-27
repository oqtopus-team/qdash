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

from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry
from qdash_qubex.tasks._multiplexed.sweep import centered_readout_group
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    Quel3HardwareStateError,
    Quel3PortRestoreError,
    guard_quel3_execution,
    managed_modified_frequencies,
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


class SuppressingManager:
    """A Qubex system manager whose restore swallows the error that ended the sweep."""

    def __init__(self) -> None:
        self.exits: list[type[BaseException] | None] = []

    def modified_sweep_configuration(self, configuration: Any) -> SuppressingManager:
        return self

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind: type[BaseException] | None, *_: object) -> bool:
        self.exits.append(kind)
        return True


def test_a_restore_may_suppress_an_ordinary_sweep_error() -> None:
    manager = SuppressingManager()

    def sweep() -> None:
        with managed_sweep_configuration(manager, "cfg"):
            raise ValueError("fit exploded")

    sweep()
    assert manager.exits == [ValueError]


def test_an_interrupt_stays_the_error_raised_when_the_restore_suppresses_it() -> None:
    manager = SuppressingManager()

    def sweep() -> None:
        with managed_sweep_configuration(manager, "cfg"):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        sweep()
    assert manager.exits == [KeyboardInterrupt]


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
    def fail() -> None:
        with guard_quel3_execution("a test"):
            raise _outcome_unknown()

    with pytest.raises(Quel3HardwareStateError, match="outcome unknown during a test") as raised:
        fail()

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


def _wrapped(error: BaseException, cause: BaseException) -> BaseException:
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("make_error", "expected"),
    [
        # The sequential batch translates an unknown outcome at the measurement.
        (_outcome_unknown, Quel3HardwareStateError),
        (lambda: Quel3HardwareStateError("hardware unknown"), Quel3HardwareStateError),
        (lambda: concurrent.futures.CancelledError("cancelled"), concurrent.futures.CancelledError),
        (lambda: CancelledRun("run cancelled"), CancelledRun),
        (asyncio.CancelledError, asyncio.CancelledError),
        # A cancellation inside a group or behind a wrapper still ends the batch.
        (lambda: ExceptionGroup("nested", [CancelledRun("run cancelled")]), ExceptionGroup),
        (lambda: _wrapped(RuntimeError("task failed"), CancelledRun("cancel")), RuntimeError),
    ],
    ids=[
        "outcome-unknown",
        "hardware-state",
        "futures-cancelled",
        "prefect-cancelled-run",
        "asyncio-cancelled",
        "grouped-cancelled-run",
        "caused-by-cancelled-run",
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
        task.batch_runner.run(backend, ["0", "1", "2"])

    # Q01's first retry raised; Q02 was never measured on the untrusted hardware.
    assert [call.label for call in sweeps.calls] == ["Q00", "Q01", "Q01"]
    assert "1" not in task._qubit_errors


class FakeQuel3Controller:
    """A QuEL-3 controller whose deployed instruments a change may lose."""

    def __init__(self) -> None:
        self.instruments = ("Q00", "Q00-ef", "RQ00")

    def get_instrument_configuration(self) -> SimpleNamespace:
        return SimpleNamespace(instruments=self.instruments)


def _quel3_owner(change: Any) -> SimpleNamespace:
    controller = FakeQuel3Controller()
    owner = SimpleNamespace(
        system_manager=SimpleNamespace(backend_kind="quel3", backend_controller=controller)
    )
    owner.modified_frequencies = lambda frequencies: change(controller, frequencies)
    return owner


def test_a_frequency_change_that_cannot_be_restored_aborts() -> None:
    @contextmanager
    def change(_controller: Any, _frequencies: Any) -> Generator[None, None, None]:
        yield
        raise OSError("deployment failed")

    with (
        pytest.raises(Quel3PortRestoreError, match="deployment failed") as raised,
        managed_modified_frequencies(_quel3_owner(change), {"Q00": 4.1}, context="a test"),
    ):
        pass

    assert aborts_batch_retry(raised.value)


def test_a_failed_frequency_change_whose_rollback_lost_an_instrument_aborts() -> None:
    @contextmanager
    def change(controller: Any, _frequencies: Any) -> Generator[None, None, None]:
        # Qubex removed Q00 to redeploy it, then neither deployment nor rollback worked.
        controller.instruments = ("Q00-ef", "RQ00")
        raise OSError("deployment failed")
        yield

    with (
        pytest.raises(Quel3PortRestoreError, match="Could not roll back"),
        managed_modified_frequencies(_quel3_owner(change), {"Q00": 4.1}, context="a test"),
    ):
        pass


def test_a_failed_frequency_change_that_rolled_back_stays_an_ordinary_error() -> None:
    @contextmanager
    def change(_controller: Any, _frequencies: Any) -> Generator[None, None, None]:
        raise OSError("deployment failed")
        yield

    with (
        pytest.raises(OSError, match="deployment failed") as raised,
        managed_modified_frequencies(_quel3_owner(change), {"Q00": 4.1}, context="a test"),
    ):
        pass

    assert not aborts_batch_retry(raised.value)


def test_a_sweep_configuration_whose_entry_rollback_failed_aborts() -> None:
    class EntryFailingManager:
        backend_kind = "qubex"

        @contextmanager
        def modified_sweep_configuration(self, _configuration: Any) -> Generator[None, None, None]:
            raise RuntimeError(RESTORE_MESSAGE) from OSError("deployment failed")
            yield

    with (
        pytest.raises(Quel3PortRestoreError, match="Could not roll back"),
        managed_sweep_configuration(EntryFailingManager(), "cfg", context="a test sweep"),
    ):
        pass


def test_an_unknown_outcome_while_measuring_the_electrical_delay_aborts() -> None:
    from qdash_qubex.tasks.cw._resonator_sweep import centered_resonator_spectroscopy

    def delay(*_args: Any, **_kwargs: Any) -> float:
        raise _outcome_unknown()

    exp = SimpleNamespace(measure_electrical_delay=delay)

    with pytest.raises(Quel3HardwareStateError, match="a resonator sweep"):
        centered_resonator_spectroscopy(
            exp,
            "Q00",
            frequency_range=[6.0, 6.1],
            power_range=[-10.0],
            n_shots=1,
            shot_interval=1.0,
        )


def test_an_unknown_outcome_in_a_plain_resonator_spectroscopy_aborts(monkeypatch) -> None:
    from qdash_qubex.tasks.cw import check_resonator_spectroscopy as module

    def spectroscopy(**_kwargs: Any) -> Any:
        raise _outcome_unknown()

    task = module.CheckResonatorSpectroscopy()
    monkeypatch.setattr(module, "supports_centered_sweep", lambda _exp: False)

    with pytest.raises(Quel3HardwareStateError, match="resonator spectroscopy of Q00"):
        task._measure(SimpleNamespace(resonator_spectroscopy=spectroscopy), "Q00", "RQ00", None)


def test_a_restore_qubex_could_not_finish_while_measuring_the_delay_aborts() -> None:
    from qdash_qubex.tasks.cw._resonator_sweep import centered_resonator_spectroscopy

    calls: list[str] = []

    def delay(target: str, **_kwargs: Any) -> float:
        # Qubex's own sweep configuration around the delay measurement failed to restore.
        calls.append(target)
        raise RuntimeError(RESTORE_MESSAGE)

    with pytest.raises(Quel3PortRestoreError, match=RESTORE_MESSAGE) as raised:
        centered_resonator_spectroscopy(
            SimpleNamespace(measure_electrical_delay=delay),
            "Q00",
            frequency_range=[6.0, 6.1],
            power_range=[-10.0],
            n_shots=1,
            shot_interval=1.0,
        )

    assert calls == ["Q00"]
    assert raised.value.abort_batch_retry is True
    # However the engine wraps it, the call runner sees an error it must not retry.
    wrapped = RuntimeError("batch failed")
    wrapped.__cause__ = raised.value
    assert aborts_batch_retry(wrapped)


class AliasController:
    """A QuEL-3 controller cache of instrument specs, which a failed restore may empty."""

    def __init__(self, *aliases: str) -> None:
        self.instruments = tuple(SimpleNamespace(alias=alias) for alias in aliases)

    def get_instrument_configuration(self) -> SimpleNamespace:
        return SimpleNamespace(instruments=self.instruments)


def _fail_after(controller: AliasController, left: tuple[Any, ...], error: Exception) -> None:
    """Leave only ``left`` deployed, then fail as the restore did."""
    controller.instruments = left
    raise error


def _alias_owner(controller: AliasController, backend_kind: str = "quel3") -> SimpleNamespace:
    return SimpleNamespace(
        system_manager=SimpleNamespace(backend_kind=backend_kind, backend_controller=controller)
    )


@pytest.mark.parametrize("error_type", [RuntimeError, ValueError, KeyError, OSError])
def test_an_error_after_which_deployed_instruments_are_gone_aborts(
    error_type: type[Exception],
) -> None:
    # Qubex redeployed the original frequencies on exit and the deployment failed
    # with an unprefixed controller error, leaving the cache without the aliases.
    controller = AliasController("RQ00", "RQ04")

    with (
        pytest.raises(Quel3PortRestoreError, match=r"no longer deployed: \['RQ00'\]") as raised,
        guard_quel3_execution("a test", owner=_alias_owner(controller)),
    ):
        _fail_after(controller, controller.instruments[1:], error_type("restore redeploy failed"))

    assert aborts_batch_retry(raised.value)
    assert isinstance(raised.value.__cause__, error_type)


def test_an_error_that_left_every_instrument_deployed_stays_ordinary() -> None:
    controller = AliasController("RQ00", "RQ04")

    with (
        pytest.raises(ValueError, match="fit failed"),
        guard_quel3_execution("a test", owner=_alias_owner(controller)),
    ):
        raise ValueError("fit failed")


def test_instrument_aliases_are_not_checked_off_quel3() -> None:
    controller = AliasController("RQ00")

    with (
        pytest.raises(ValueError, match="fit failed"),
        guard_quel3_execution("a test", owner=_alias_owner(controller, backend_kind="quel1")),
    ):
        _fail_after(controller, (), ValueError("fit failed"))
