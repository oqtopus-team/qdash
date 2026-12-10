"""Backend side of the plugin: the QDash adapter, its Qibocal runtime, and the emulator.

Importing this package loads only :mod:`~qdash_qibocal_emulator.backend.adapter` and
:mod:`~qdash_qibocal_emulator.backend.wiring`, neither of which imports Qibocal or Qibolab.
:mod:`~qdash_qibocal_emulator.backend.runtime` and
:mod:`~qdash_qibocal_emulator.backend.emulator` import them, and the adapter loads the
runtime only when it connects.
"""

from qdash_qibocal_emulator.backend.adapter import (
    DEFAULT_PLATFORM,
    MISSING_QIBOCAL_MESSAGE,
    ProtocolOutput,
    QibocalEmulatorBackend,
    QibocalEmulatorOptions,
    QubitTarget,
)
from qdash_qibocal_emulator.backend.wiring import platform_to_wiring_ir

__all__ = [
    "DEFAULT_PLATFORM",
    "MISSING_QIBOCAL_MESSAGE",
    "ProtocolOutput",
    "QibocalEmulatorBackend",
    "QibocalEmulatorOptions",
    "QubitTarget",
    "platform_to_wiring_ir",
]
