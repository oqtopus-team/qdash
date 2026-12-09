"""Wiring configuration loading shared by the 1-qubit and CR schedulers."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from qdash.common.wiring_ir import wiring_rows_to_ir

if TYPE_CHECKING:
    from qdash.plugin_sdk import WiringIR


def declared_wiring_path(chip_id: str, backend_name: str | None = None) -> Path | None:
    """The ``wiring.yaml`` that backend ``backend_name`` declares for ``chip_id``, if any.

    ``backend_name`` defaults to the deployment's default backend. None means
    the backend keeps no wiring file (for example a database-only backend);
    the returned path is not checked for existence.
    """
    from qdash.workflow.backends.registry import backend_class

    return backend_class(backend_name).default_wiring_config_path(chip_id)


def default_wiring_path(chip_id: str, backend_name: str | None = None) -> Path:
    """The ``wiring.yaml`` that backend ``backend_name`` declares for ``chip_id``.

    ``backend_name`` defaults to the deployment's default backend.

    Raises:
        FileNotFoundError: The backend declares no wiring file.
    """
    path = declared_wiring_path(chip_id, backend_name)
    if path is None:
        from qdash.workflow.backends.registry import backend_class

        label = backend_name if backend_name is not None else backend_class(None).name
        msg = (
            f"Backend {label!r} declares no wiring configuration for chip {chip_id!r}; "
            "pass wiring_config_path or override BaseBackend.default_wiring_config_path"
        )
        raise FileNotFoundError(msg)
    return path


def _read_wiring_file(chip_id: str, wiring_path: Path) -> list[dict[str, Any]]:
    if not wiring_path.exists():
        msg = f"Wiring config not found: {wiring_path}"
        raise FileNotFoundError(msg)

    yaml_data = yaml.safe_load(wiring_path.read_text())
    if chip_id in yaml_data:
        entries: list[dict[str, Any]] = yaml_data[chip_id]
        return entries
    return [entry for group in yaml_data.values() for entry in group]


def load_wiring_config(
    chip_id: str,
    wiring_config_path: str | Path | None,
    *,
    backend_name: str | None = None,
) -> list[dict[str, Any]]:
    """MUX entries of the chip's ``wiring.yaml``.

    ``wiring_config_path`` defaults to :func:`default_wiring_path` of
    ``chip_id`` on ``backend_name``. A top-level ``chip_id`` key selects that
    chip's list; otherwise the top-level keys are group names (e.g. ``"A2"``)
    whose lists are flattened in file order.

    Raises:
        FileNotFoundError: The wiring file does not exist, or the backend
            declares none.
    """
    if wiring_config_path is not None:
        wiring_path = Path(wiring_config_path)
    else:
        wiring_path = default_wiring_path(chip_id, backend_name)
    return _read_wiring_file(chip_id, wiring_path)


def load_optional_wiring_config(
    chip_id: str,
    wiring_config_path: str | Path | None,
    *,
    backend_name: str | None = None,
) -> list[dict[str, Any]] | None:
    """Like :func:`load_wiring_config`, but None when there is no wiring to load.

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
    """The chip's wiring as a ``WiringIR``, for the scheduler plugins.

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
