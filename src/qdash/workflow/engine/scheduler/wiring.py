"""Wiring configuration loading shared by the 1-qubit and CR schedulers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def default_wiring_path(chip_id: str, backend_name: str | None = None) -> Path:
    """The ``wiring.yaml`` that backend ``backend_name`` declares for ``chip_id``.

    ``backend_name`` defaults to the deployment's default backend.

    Raises:
        FileNotFoundError: The backend declares no wiring file.
    """
    from qdash.workflow.backends.registry import backend_class

    backend = backend_class(backend_name)
    path = backend.default_wiring_config_path(chip_id)
    if path is None:
        label = backend_name if backend_name is not None else backend.name
        msg = (
            f"Backend {label!r} declares no wiring configuration for chip {chip_id!r}; "
            "pass wiring_config_path or override BaseBackend.default_wiring_config_path"
        )
        raise FileNotFoundError(msg)
    return path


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

    if not wiring_path.exists():
        msg = f"Wiring config not found: {wiring_path}"
        raise FileNotFoundError(msg)

    yaml_data = yaml.safe_load(wiring_path.read_text())
    if chip_id in yaml_data:
        entries: list[dict[str, Any]] = yaml_data[chip_id]
        return entries
    return [entry for group in yaml_data.values() for entry in group]
