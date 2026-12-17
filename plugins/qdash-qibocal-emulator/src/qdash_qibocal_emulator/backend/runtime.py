"""Default Qibocal session: a Qibolab platform driven through a Qibocal ``Executor``.

This module and :mod:`qdash_qibocal_emulator.backend.emulator`, which it imports, are the
only ones that import ``qibocal`` or ``qibolab``; the backend imports this module when it connects. When the
configured platform is the default ``emulator`` and neither the runcard folder nor
``$QIBOLAB_PLATFORMS`` provides it, the session falls back to the built-in emulator.
It was written against qibocal 0.2.7 and qibolab 0.2.x, where a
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
from qibolab import Platform, create_platform, locate_platform

from qdash_qibocal_emulator.backend.adapter import (
    DEFAULT_PLATFORM,
    ProtocolOutput,
    QibocalEmulatorOptions,
    QubitTarget,
)
from qdash_qibocal_emulator.backend.emulator import create_emulator_platform
from qdash_qibocal_emulator.backend.platform_guard import platform_construction

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping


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
    calibration = calibrated.calibration or Calibration()
    calibrated.calibration = calibration
    for qubit in calibrated.qubits:
        calibration.single_qubits.setdefault(qubit, QubitCalibration())
    return calibrated


def _qubit_calibration(platform: CalibrationPlatform, qubit: QubitTarget) -> QubitCalibration:
    if platform.calibration is None:
        raise RuntimeError("The Qibocal platform has no calibration")
    return platform.calibration.single_qubits[qubit]


def _set_readout_frequency(platform: CalibrationPlatform, qubit: QubitTarget, hz: float) -> None:
    update.readout_frequency(hz, platform, qubit)
    # Qibocal protocols probe at the dressed frequency when the calibration has one.
    _qubit_calibration(platform, qubit).resonator.dressed_frequency = hz


def _set_qubit_frequency(platform: CalibrationPlatform, qubit: QubitTarget, hz: float) -> None:
    update.drive_frequency(hz, platform, qubit)
    _qubit_calibration(platform, qubit).qubit.frequency_01 = hz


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


def _external_platform_exists(name: str, runcard: str | None) -> bool:
    """Return whether ``runcard`` or ``$QIBOLAB_PLATFORMS`` holds a platform folder ``name``.

    This uses Qibolab's own lookup, which raises ``RuntimeError`` when the search path is
    unset and ``ValueError`` when no folder matches, without loading the platform.
    """
    with _platform_search_path(runcard):
        try:
            locate_platform(name)
        except (RuntimeError, ValueError):
            return False
    return True


def load_platform(options: QibocalEmulatorOptions) -> Platform:
    """Return the Qibolab platform ``options.platform``.

    A platform folder found in ``options.runcard`` or ``$QIBOLAB_PLATFORMS`` always wins,
    and any error raised while loading it propagates. Only the default name, ``emulator``,
    falls back to the built-in emulator, and only when no folder of that name exists, so a
    broken external platform never silently turns into simulated data.

    It may run on a worker thread, as when QDash runs MUXes in parallel; see
    :func:`~qdash_qibocal_emulator.backend.platform_guard.platform_construction`.
    """
    with platform_construction():
        if options.platform == DEFAULT_PLATFORM and not _external_platform_exists(
            options.platform, options.runcard
        ):
            return create_emulator_platform()
        with _platform_search_path(options.runcard):
            return create_platform(options.platform)


def open_executor_session(options: QibocalEmulatorOptions) -> ExecutorSession:
    """Load and connect the Qibolab platform ``options.platform``."""
    # Wrapping the platform in a CalibrationPlatform builds it again, so it needs the guard too.
    with platform_construction():
        platform = _calibration_platform(load_platform(options))
    platform.connect()
    return ExecutorSession(platform)
