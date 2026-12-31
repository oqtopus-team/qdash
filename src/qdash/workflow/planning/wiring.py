"""Every read of a chip's wiring: the scheduler's device, the target planners, and the
one-qubit and CR schedulers of the step runtime.

:func:`load_wiring` is the wiring a backend instance describes (its ``load_wiring_ir``,
else the ``wiring.yaml`` its ``WiringCapability`` names); the functions after it read a
backend's declared ``wiring.yaml`` by name, for callers without an instance.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from qdash.plugin_sdk.wiring import wiring_rows, wiring_rows_to_ir

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend, WiringIR


def load_wiring(backend: BaseBackend, chip_id: str) -> WiringIR | None:
    """The chip's wiring as ``backend`` gives it: its ``load_wiring_ir(chip_id)``, else the
    ``wiring.yaml`` its :class:`~qdash.plugin_sdk.WiringCapability` names; ``None``
    without either."""
    from qdash.plugin_sdk import WiringCapability

    # Asked of the instance: a backend whose wiring comes from its options (QM's QuAM
    # state) describes it only there.
    loaded = backend.load_wiring_ir(chip_id)
    if loaded is not None:
        return loaded
    capability = backend.get_capability(WiringCapability)
    path = capability.wiring_config_path(chip_id) if capability is not None else None
    if path is None or not path.exists():
        return None
    document = yaml.safe_load(path.read_text())
    return wiring_rows_to_ir(wiring_rows(document, chip_id, source=str(path)))


def declared_wiring_path(chip_id: str, backend_name: str | None = None) -> Path | None:
    """The ``wiring.yaml`` that backend ``backend_name`` declares for ``chip_id``, if any.

    ``backend_name`` defaults to the deployment's default backend. None means
    the backend keeps no wiring file (for example a database-only backend);
    the returned path is not checked for existence.
    """
    from qdash.plugin_sdk import WiringCapability
    from qdash.workflow.backends.adapters import resolve_backend_class_capability
    from qdash.workflow.backends.registry import backend_class

    wiring = resolve_backend_class_capability(backend_class(backend_name), WiringCapability)
    return None if wiring is None else wiring.wiring_config_path(chip_id)


def _read_wiring_file(chip_id: str, wiring_path: Path) -> list[dict[str, Any]]:
    if not wiring_path.exists():
        msg = f"Wiring config not found: {wiring_path}"
        raise FileNotFoundError(msg)

    yaml_data = yaml.safe_load(wiring_path.read_text())
    if chip_id in yaml_data:
        entries: list[dict[str, Any]] = yaml_data[chip_id]
        return entries
    return [entry for group in yaml_data.values() for entry in group]


def load_optional_wiring_config(
    chip_id: str,
    wiring_config_path: str | Path | None,
    *,
    backend_name: str | None = None,
) -> list[dict[str, Any]] | None:
    """MUX entries of the chip's ``wiring.yaml``, or None when there is no wiring to load.

    ``wiring_config_path`` defaults to the file that backend ``backend_name``
    declares for ``chip_id`` (see :func:`declared_wiring_path`). A top-level
    ``chip_id`` key selects that chip's list; otherwise the top-level keys are
    group names (e.g. ``"A2"``) whose lists are flattened in file order.

    None is returned only when ``wiring_config_path`` is None and the backend
    declares no wiring file, so the schedulers can tell a database-only
    backend from a misconfigured one.

    Raises:
        FileNotFoundError: The explicit or backend-declared wiring file does
            not exist.
    """
    if wiring_config_path is not None:
        return _read_wiring_file(chip_id, Path(wiring_config_path))
    wiring_path = declared_wiring_path(chip_id, backend_name)
    if wiring_path is None:
        return None
    return _read_wiring_file(chip_id, wiring_path)


def load_backend_wiring_ir(
    chip_id: str,
    *,
    backend_name: str | None = None,
    wiring_config_path: str | Path | None = None,
) -> WiringIR | None:
    """The chip's wiring as a ``WiringIR``, for QDash's scheduling.

    An explicit ``wiring_config_path`` is read as a Qubex ``wiring.yaml``. Otherwise
    backend ``backend_name`` (the deployment's default when None) converts its own wiring
    through ``BaseBackend.load_wiring_ir``; None means it describes none.

    Raises:
        FileNotFoundError: The explicit wiring file, or the one the backend reads, does
            not exist.
    """
    if wiring_config_path is not None:
        return wiring_rows_to_ir(_read_wiring_file(chip_id, Path(wiring_config_path)))
    from qdash.workflow.backends.registry import backend_class

    return backend_class(backend_name).load_wiring_ir(chip_id)


class WiringResourceCache:
    """The chip's wiring rows and backend ``WiringIR``, each loaded once per scheduler.

    The rows come from ``wiring_config_path``, else from the file that backend
    ``backend_name`` declares. A backend that declares none is database-only: its rows
    are empty, :attr:`declared` turns False, and the schedulers fall back to the
    backend's ``WiringIR``.
    """

    def __init__(
        self,
        chip_id: str,
        wiring_config_path: str | Path | None = None,
        backend_name: str | None = None,
    ) -> None:
        self.chip_id = chip_id
        self.wiring_config_path = wiring_config_path
        self.backend_name = backend_name
        self._rows: list[dict[str, Any]] | None = None
        self._declared = True
        self._wiring_ir: WiringIR | None = None
        self._wiring_ir_loaded = False

    @property
    def declared(self) -> bool:
        """False once loading found that the backend declares no wiring file."""
        return self._declared

    def rows(self) -> list[dict[str, Any]]:
        """Wiring rows; empty when the backend declares no wiring.

        Raises:
            FileNotFoundError: If an explicit or backend-declared wiring file is missing.
        """
        if self._rows is None:
            rows = load_optional_wiring_config(
                self.chip_id, self.wiring_config_path, backend_name=self.backend_name
            )
            self._declared = rows is not None
            self._rows = rows if rows is not None else []
        return self._rows

    def wiring_ir(self) -> WiringIR | None:
        """The backend's ``WiringIR`` of the chip, or None when it describes none."""
        if not self._wiring_ir_loaded:
            self._wiring_ir = load_backend_wiring_ir(self.chip_id, backend_name=self.backend_name)
            self._wiring_ir_loaded = True
        return self._wiring_ir
