"""Runtime overlay that lets Qubex load wired qubits missing a frequency.

Qubex activates a qubit only when both ``control_frequency`` and
``readout_frequency`` resolve for it. ``meta.default`` in those files replaces
only ``null``/NaN values of keys already listed in ``data``; a qubit missing
from ``data`` stays unresolved unless the legacy ``props.yaml`` lists it. Such a
qubit can then never be measured, so the tasks that would record its
frequencies cannot run.

:func:`prepare_qubex_params_overlay` hands Qubex a temporary params directory
in which those files also list each unresolved wired target qubit, set to
``meta.default`` or to the in-band default the chip scaffold seeds
(``qdash.api.services.chip.config_scaffold``). Every other entry links back to
the real directory, and no file on disk is modified, so calibrated values are
still written to and read from the real params directory.
"""

from __future__ import annotations

import logging
import math
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from types import TracebackType

logger = logging.getLogger(__name__)

FREQUENCY_FILES: tuple[str, ...] = ("control_frequency.yaml", "readout_frequency.yaml")
LEGACY_PROPS_FILE = "props.yaml"
QUBITS_PER_MUX = 4

# Mirrors config_scaffold: box types whose readout band is 5.75-6.75 GHz use the
# low band, every other type the high band. Values are in GHz.
LOW_BAND_BOX_TYPES = frozenset({"quel3", "quel1se-riken8"})
BAND_FREQUENCY_DEFAULTS: dict[str, dict[str, float]] = {
    "high": {"control_frequency.yaml": 8.0, "readout_frequency.yaml": 10.25},
    "low": {"control_frequency.yaml": 4.0, "readout_frequency.yaml": 6.25},
}

_UNITS_PER_GHZ: dict[str, float] = {"hz": 1e9, "khz": 1e6, "mhz": 1e3, "ghz": 1.0}


class QubexParamsOverlay:
    """A params directory for Qubex, temporary only when values had to be filled.

    Use it as a context manager or call :meth:`close`; closing removes the
    temporary directory and is safe to repeat.
    """

    def __init__(
        self,
        path: Path,
        *,
        temp_dir: tempfile.TemporaryDirectory[str] | None = None,
        filled: dict[str, list[str]] | None = None,
    ) -> None:
        self._path = path
        self._temp_dir = temp_dir
        self._filled: dict[str, list[str]] = filled or {}

    @property
    def path(self) -> Path:
        """The directory to pass to Qubex as ``params_dir``."""
        return self._path

    @property
    def filled(self) -> dict[str, list[str]]:
        """Qubit labels filled at runtime, keyed by file name."""
        return {name: list(labels) for name, labels in self._filled.items()}

    @property
    def is_active(self) -> bool:
        """Whether a temporary directory backs this overlay."""
        return self._temp_dir is not None

    def close(self) -> None:
        """Remove the temporary directory, if any."""
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def __enter__(self) -> QubexParamsOverlay:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def prepare_qubex_params_overlay(
    config_dir: str | Path,
    params_dir: str | Path,
    *,
    chip_id: str,
    qubits: list[int] | None = None,
    muxes: list[int] | None = None,
) -> QubexParamsOverlay:
    """Return a params directory in which every target wired qubit has frequencies.

    Targets are ``qubits`` plus the qubits of ``muxes``, limited to qubits that
    ``wiring.yaml`` wires; with neither given, every wired qubit. When no target
    lacks a frequency the overlay points at ``params_dir`` itself.
    """
    params_path = Path(params_dir)
    if not params_path.is_dir():
        return QubexParamsOverlay(params_path)
    config_path = Path(config_dir)

    wiring_rows = _wiring_rows(config_path, chip_id)
    wired = _wired_indices(wiring_rows) if wiring_rows is not None else None
    targets = _target_indices(wired, qubits, muxes)
    if not targets:
        return QubexParamsOverlay(params_path)

    payloads = {name: _read_structured(params_path / name) for name in FREQUENCY_FILES}
    digits = _label_digits(config_path, chip_id, payloads, targets)
    labels = {index: f"Q{index:0{digits}d}" for index in targets}
    legacy = _legacy_props(params_path, chip_id, digits)
    bands = _mux_bands(config_path, wiring_rows or [])

    overlaid: dict[str, dict[str, Any]] = {}
    filled: dict[str, list[str]] = {}
    for name in FREQUENCY_FILES:
        payload = payloads[name]
        meta: dict[str, Any] = dict(payload.get("meta") or {})
        data: dict[Any, Any] = dict(payload.get("data") or {})
        normalized = {_normalize_key(key, digits): value for key, value in data.items()}
        default = _finite_float(meta.get("default"))
        legacy_values = legacy.get(name.removesuffix(".yaml"), {})
        fills: dict[str, float] = {}
        for index in targets:
            label = labels[index]
            if label in normalized:
                value = normalized[label]
                if not _is_missing(value) or default is not None:
                    continue
            elif _is_finite_number(legacy_values.get(label)):
                continue
            if default is not None:
                fills[label] = default
            else:
                band = bands.get(index // QUBITS_PER_MUX) or _fallback_band(config_path)
                fills[label] = _from_ghz(BAND_FREQUENCY_DEFAULTS[band][name], meta.get("unit"))
        if not fills:
            continue
        for label, value in fills.items():
            existing_key = next(
                (key for key in data if _normalize_key(key, digits) == label), label
            )
            data[existing_key] = value
        meta.setdefault("unit", "GHz")
        overlaid[name] = {"meta": meta, "data": data}
        filled[name] = sorted(fills)

    if not overlaid:
        return QubexParamsOverlay(params_path)

    temp_dir = tempfile.TemporaryDirectory(prefix="qdash-qubex-params-")
    try:
        overlay_path = Path(temp_dir.name)
        for entry in params_path.iterdir():
            if entry.name not in overlaid:
                (overlay_path / entry.name).symlink_to(entry.absolute())
        for name, payload in overlaid.items():
            with (overlay_path / name).open("w", encoding="utf-8") as f:
                yaml.safe_dump(payload, f, sort_keys=False, allow_unicode=True)
    except BaseException:
        temp_dir.cleanup()
        raise

    for name, filled_labels in filled.items():
        logger.info(
            "Qubex params overlay for chip %s: %s lacks %s; filled with defaults at "
            "runtime (%s is unchanged).",
            chip_id,
            name,
            ", ".join(filled_labels),
            params_path / name,
        )
    return QubexParamsOverlay(overlay_path, temp_dir=temp_dir, filled=filled)


def _load_yaml(path: Path) -> Any:
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def _read_structured(path: Path) -> dict[str, Any]:
    """Load a per-file params YAML, rejecting the shapes Qubex rejects.

    A malformed frequency file must fail here: treating it as empty would hand
    Qubex default frequencies in place of the broken file.
    """
    payload = _load_yaml(path)
    if payload is None:
        return {"meta": {}, "data": {}}
    if not isinstance(payload, dict) or not ("data" in payload or "meta" in payload):
        msg = f"Per-file params must be structured with 'meta'/'data' mappings: {path}"
        raise TypeError(msg)
    meta = payload.get("meta") or {}
    data = payload.get("data") or {}
    if not isinstance(meta, dict):
        msg = f"'meta' must be a mapping in {path}"
        raise TypeError(msg)
    if not isinstance(data, dict):
        msg = f"'data' must be a mapping in {path}"
        raise TypeError(msg)
    return {"meta": meta, "data": data}


def _keyed_entry(payload: Any, keys: list[str]) -> Any:
    if not isinstance(payload, dict) or not payload:
        return None
    for key in keys:
        if key in payload:
            return payload[key]
    if len(payload) == 1:
        return next(iter(payload.values()))
    return None


def _system_keys(config_dir: Path, chip_id: str) -> list[str]:
    """``chip_id`` first, then every system in ``system.yaml`` that uses the chip."""
    keys = [chip_id]
    systems = _load_yaml(config_dir / "system.yaml")
    if isinstance(systems, dict):
        for system_id, entry in systems.items():
            if isinstance(entry, dict) and entry.get("chip_id") == chip_id:
                keys.append(str(system_id))
    return keys


def _wiring_rows(config_dir: Path, chip_id: str) -> list[dict[str, Any]] | None:
    """The wiring rows for the chip, or None when ``wiring.yaml`` gives none."""
    payload = _load_yaml(config_dir / "wiring.yaml")
    rows = _keyed_entry(payload, _system_keys(config_dir, chip_id))
    if not isinstance(rows, list):
        return None
    return [row for row in rows if isinstance(row, dict)]


def _wired_indices(rows: list[dict[str, Any]]) -> set[int]:
    indices: set[int] = set()
    for row in rows:
        mux = row.get("mux")
        if isinstance(mux, int) and not isinstance(mux, bool) and mux >= 0:
            indices.update(mux * QUBITS_PER_MUX + slot for slot in range(QUBITS_PER_MUX))
    return indices


def _target_indices(
    wired: set[int] | None, qubits: list[int] | None, muxes: list[int] | None
) -> list[int]:
    requested = {int(q) for q in qubits or []}
    requested.update(
        int(m) * QUBITS_PER_MUX + slot for m in muxes or [] for slot in range(QUBITS_PER_MUX)
    )
    if not requested:
        return sorted(wired or set())
    if wired is not None:
        requested &= wired
    return sorted(index for index in requested if index >= 0)


def _label_digits(
    config_dir: Path,
    chip_id: str,
    payloads: dict[str, dict[str, Any]],
    targets: list[int],
) -> int:
    """Digits of a qubit label, as Qubex derives them from ``n_qubits``."""
    chip = _keyed_entry(_load_yaml(config_dir / "chip.yaml"), [chip_id])
    n_qubits = chip.get("n_qubits") if isinstance(chip, dict) else None
    if isinstance(n_qubits, int) and not isinstance(n_qubits, bool) and n_qubits > 0:
        return len(str(n_qubits - 1))
    for payload in payloads.values():
        for key in payload.get("data", {}):
            if isinstance(key, str) and key.startswith("Q") and key[1:].isdigit():
                return len(key) - 1
    return 3 if max(targets) >= 100 else 2


def _normalize_key(key: Any, digits: int) -> Any:
    """Map an index key (``38`` or ``"38"``) to its label; keep other keys."""
    if isinstance(key, int) and not isinstance(key, bool):
        return f"Q{key:0{digits}d}"
    if isinstance(key, str) and key.isdigit():
        return f"Q{int(key):0{digits}d}"
    return key


def _legacy_props(params_dir: Path, chip_id: str, digits: int) -> dict[str, dict[str, Any]]:
    """Per-parameter maps of the legacy ``props.yaml`` with label keys."""
    entry = _keyed_entry(_load_yaml(params_dir / LEGACY_PROPS_FILE), [chip_id])
    if not isinstance(entry, dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for param, values in entry.items():
        if isinstance(values, dict):
            result[str(param)] = {_normalize_key(k, digits): v for k, v in values.items()}
    return result


def _box_types(config_dir: Path) -> dict[str, str]:
    boxes = _load_yaml(config_dir / "box.yaml")
    if not isinstance(boxes, dict):
        return {}
    return {
        str(box_id): str(box["type"])
        for box_id, box in boxes.items()
        if isinstance(box, dict) and box.get("type")
    }


def _box_id(port: str) -> str:
    return port.split(":", 1)[0] if ":" in port else port.rsplit("-", 1)[0]


def _band_of(box_type: str) -> str:
    return "low" if box_type in LOW_BAND_BOX_TYPES else "high"


def _mux_bands(config_dir: Path, rows: list[dict[str, Any]]) -> dict[int, str]:
    """The band of each MUX's readout box, for MUXes whose box type is known."""
    types = _box_types(config_dir)
    bands: dict[int, str] = {}
    for row in rows:
        mux = row.get("mux")
        port = row.get("read_out")
        if not isinstance(mux, int) or not port:
            continue
        box_type = types.get(_box_id(str(port)))
        if box_type is not None:
            bands[mux] = _band_of(box_type)
    return bands


def _fallback_band(config_dir: Path) -> str:
    """Low band only when every known box is a low-band type."""
    types = set(_box_types(config_dir).values())
    if types and all(box_type in LOW_BAND_BOX_TYPES for box_type in types):
        return "low"
    return "high"


def _from_ghz(value_ghz: float, unit: Any) -> float:
    scale = _UNITS_PER_GHZ.get(unit.strip().lower(), 1.0) if isinstance(unit, str) else 1.0
    return value_ghz * scale


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _finite_float(value: Any) -> float | None:
    return float(value) if _is_finite_number(value) else None


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, float) and not math.isfinite(value))
