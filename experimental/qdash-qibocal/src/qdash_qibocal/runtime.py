"""Default Qibocal session: a Qibolab platform driven through a Qibocal ``Executor``.

This is the only module that imports ``qibocal`` and ``qibolab``; the backend imports it
when it connects. It was written against qibocal 0.2.7 and qibolab 0.2.x, where a
protocol is bound with ``qibocal.protocols.PROTOCOLS[name](**parameters)`` and executed
by calling an ``Executor``.

The executor runs with ``update=False``: QDash owns the calibration state and applies the
values it resolved from its database before each protocol through
:meth:`ExecutorSession.apply_parameters`, so a fit never changes the platform silently.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from importlib import metadata
from typing import TYPE_CHECKING, Any, Final

from qibocal import update
from qibocal.auto.execute import Executor
from qibocal.calibration import CalibrationPlatform
from qibocal.calibration.calibration import Calibration, QubitCalibration
from qibocal.protocols import PROTOCOLS
from qibolab import create_platform

from qdash_qibocal.backend import ProtocolOutput, QibocalOptions, QubitTarget

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

    from qibolab import Platform

PLATFORMS_ENV: Final = "QIBOLAB_PLATFORMS"


@contextmanager
def _platform_search_path(runcard: str | None) -> Generator[None, None, None]:
    """Search ``runcard`` for platforms before ``$QIBOLAB_PLATFORMS`` while loading one."""
    if runcard is None:
        yield
        return
    previous = os.environ.get(PLATFORMS_ENV)
    os.environ[PLATFORMS_ENV] = (
        runcard if previous is None or previous == "" else os.pathsep.join((runcard, previous))
    )
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(PLATFORMS_ENV, None)
        else:
            os.environ[PLATFORMS_ENV] = previous


def _calibration_platform(platform: Platform) -> CalibrationPlatform:
    """Wrap ``platform`` with its Qibocal calibration, starting empty when it has none.

    The built-in ``dummy`` platform has no directory, so ``from_platform`` cannot locate
    its ``calibration.json``.
    """
    try:
        calibrated = CalibrationPlatform.from_platform(platform)
    except (RuntimeError, ValueError):
        calibrated = CalibrationPlatform(**vars(platform), calibration=Calibration())
    if calibrated.calibration is None:
        calibrated.calibration = Calibration()
    for qubit in calibrated.qubits:
        calibrated.calibration.single_qubits.setdefault(qubit, QubitCalibration())
    return calibrated


def _set_readout_frequency(platform: CalibrationPlatform, qubit: QubitTarget, hz: float) -> None:
    update.readout_frequency(hz, platform, qubit)
    # Qibocal protocols probe at the dressed frequency when the calibration has one.
    platform.calibration.single_qubits[qubit].resonator.dressed_frequency = hz


def _set_qubit_frequency(platform: CalibrationPlatform, qubit: QubitTarget, hz: float) -> None:
    update.drive_frequency(hz, platform, qubit)
    platform.calibration.single_qubits[qubit].qubit.frequency_01 = hz


def _set_readout_amplitude(platform: CalibrationPlatform, qubit: QubitTarget, amp: float) -> None:
    update.readout_amplitude(amp, platform, qubit)


def _set_pi_amplitude(platform: CalibrationPlatform, qubit: QubitTarget, amp: float) -> None:
    update.drive_amplitude(amp, False, platform, qubit)


def _set_pi_duration(platform: CalibrationPlatform, qubit: QubitTarget, ns: float) -> None:
    update.drive_duration(ns, False, platform, qubit)


_APPLIERS: Final[Mapping[str, Callable[[CalibrationPlatform, QubitTarget, float], None]]] = {
    "readout_frequency": _set_readout_frequency,
    "qubit_frequency": _set_qubit_frequency,
    "readout_amplitude": _set_readout_amplitude,
    "pi_amplitude": _set_pi_amplitude,
    "pi_duration": _set_pi_duration,
}


class ExecutorSession:
    """A connected Qibolab platform and the Qibocal executor that runs protocols on it."""

    def __init__(self, platform: CalibrationPlatform) -> None:
        self.platform = platform
        self._executor = Executor(platform, update=False)

    def apply_parameters(self, target: QubitTarget, parameters: Mapping[str, float]) -> None:
        """Set the given QDash parameters, already in Qibolab units, on qubit ``target``."""
        for name, value in parameters.items():
            applier = _APPLIERS.get(name)
            if applier is None:
                raise ValueError(f"Qibocal session cannot apply parameter {name!r}")
            applier(self.platform, target, value)

    def run_protocol(
        self, protocol_name: str, targets: list[QubitTarget], parameters: Mapping[str, Any]
    ) -> ProtocolOutput:
        """Acquire, fit, and report Qibocal ``protocol_name`` on ``targets``."""
        protocol = PROTOCOLS.get(protocol_name)
        if protocol is None:
            raise ValueError(f"Unknown Qibocal protocol {protocol_name!r}")
        completed = self._executor(protocol(**dict(parameters)), targets=targets)
        return ProtocolOutput(results=completed.results, data=completed.data)

    def version(self) -> str:
        """Return the Qibocal and Qibolab versions and the platform name."""
        return (
            f"qibocal {metadata.version('qibocal')}, qibolab {metadata.version('qibolab')} "
            f"({self.platform.name})"
        )

    def close(self) -> None:
        """Disconnect the platform."""
        if self.platform.is_connected:
            self.platform.disconnect()


def open_executor_session(options: QibocalOptions) -> ExecutorSession:
    """Load and connect the Qibolab platform ``options.platform``."""
    with _platform_search_path(options.runcard):
        platform = _calibration_platform(create_platform(options.platform))
    platform.connect()
    return ExecutorSession(platform)
