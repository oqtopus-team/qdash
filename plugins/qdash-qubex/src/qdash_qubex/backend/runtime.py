"""The boundary between the Qubex backend and the ``qubex`` library.

``qdash-qubex`` installs without ``qubex`` unless its ``backend`` extra is selected, so QDash
imports the backend, the API reads the manifest, and the configuration tree layer runs without
it. The adapter reaches ``qubex`` only through this module, which imports the library inside
:func:`load_qubex` and never at module level. A test replaces ``qubex.Experiment`` and the
adapter builds that replacement, because :func:`experiment_class` reads it at call time.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Final, cast

from qdash.plugin_sdk import TaskTypes

if TYPE_CHECKING:
    from collections.abc import Mapping
    from types import ModuleType

    from qubex import Experiment

QUBEX_MODULE: Final = "qubex"
"""The import name of the Qubex library."""

MISSING_QUBEX_MESSAGE: Final = (
    "QubexBackend is not available. Did you install qubex? "
    "Install qdash-qubex with its backend extra (qdash-qubex[backend]), as the worker image does."
)


def load_qubex() -> ModuleType:
    """Import the ``qubex`` library.

    Raises:
        ImportError: If it is not installed, naming the extra that installs it.
    """
    try:
        return importlib.import_module(QUBEX_MODULE)
    except ImportError as err:
        raise ImportError(MISSING_QUBEX_MESSAGE) from err


def experiment_class() -> type[Experiment]:
    """The ``qubex.Experiment`` class a backend session builds.

    Raises:
        ImportError: If ``qubex`` is not installed.
    """
    return cast("type[Experiment]", load_qubex().Experiment)


def qubex_version() -> str:
    """The installed ``qubex`` release.

    Raises:
        ImportError: If ``qubex`` is not installed.
    """
    load_qubex()
    from qubex.version import get_version

    return str(get_version())


def session_qubits(config: Mapping[str, Any]) -> list[int]:
    """The qubit indices a session drives, from its ``task_type`` and ``qids``.

    A qubit session drives each qid (``["0", "1"]`` gives ``[0, 1]``); a coupling session
    drives both qubits of each pair, once each (``["0-1", "1-2"]`` gives ``[0, 1, 2]``). Any
    other task type leaves the choice to Qubex, which then drives every qubit.
    """
    qids = config.get("qids", [])
    task_type = config.get("task_type")
    if task_type == TaskTypes.QUBIT:
        return [int(qid) for qid in qids]
    if task_type == TaskTypes.COUPLING:
        return sorted({int(qubit) for qid in qids for qubit in qid.split("-")})
    return []


__all__ = [
    "MISSING_QUBEX_MESSAGE",
    "QUBEX_MODULE",
    "experiment_class",
    "load_qubex",
    "qubex_version",
    "session_qubits",
]
