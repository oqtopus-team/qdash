"""Write accepted calibration parameters back to a native ``quantum_device.json``.

Measuring and applying are separate steps. A task only measures and stores its outputs in
QDash; nothing here runs during a measurement. QDash calls the
:class:`QuantumDeviceExporter` this module provides (through the SDK's
``ConfigPersistenceCapability.create_params_updater``) only for outputs it accepted and wrote
to its database, and only when the deployment set ``quantum_device_export``. The running
``HardwareAgent`` keeps the device it loaded; an export takes effect when the backend next
connects.

An export:

- maps each supported QDash parameter to one field of the device element
  (:data:`EXPORT_FIELDS`), converting from QDash's canonical unit to the SI unit the
  ``QuantumDevice`` uses, and refuses a value that is not finite, a bool, or in an
  unconvertible unit;
- changes only those fields: the rest of the document, including ``NaN`` values and key
  order, is written back as it was read;
- writes the file atomically, keeps a copy of every exported version and appends an audit
  record (who, what, before and after, digests) under ``<export>.history/``;
- reads the file back and checks the whole document round-trips, restoring the previous
  file if it does not.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from typing_extensions import override

from qdash.plugin_sdk import (
    ConfigPersistenceCapability,
    ParameterModel,
    ParamsApplyRecord,
    ParamsFieldUndo,
    ParamsFileUndo,
    ParamsRollbackResult,
    Unit,
    convert_unit,
    parse_unit,
)
from qdash_qblox.backend.config import NativeConfigError, read_json_document


@dataclass(frozen=True)
class ExportField:
    """Where one QDash parameter lands in a device element.

    Attributes:
        path: The field under the element, such as ``("clock_freqs", "f01")``.
        unit: The QDash unit the parameter is stored in.
        native_unit: The unit the ``QuantumDevice`` field holds.

    """

    path: tuple[str, ...]
    unit: Unit
    native_unit: Unit

    def to_native(self, value: float, unit: str) -> float:
        """Convert ``value`` in ``unit`` (empty means the canonical unit) to the native unit.

        Raises:
            ValueError: If the unit is neither the canonical one nor convertible to it.

        """
        source = self.unit if not unit else parse_unit(unit)
        if source == self.native_unit:
            return value
        if self.unit in (Unit.au, Unit.none):
            raise ValueError(f"Expected unit {self.unit.value!r}, got {unit!r}")
        return convert_unit(value, source, self.native_unit)


EXPORT_FIELDS: Final[Mapping[str, ExportField]] = {
    "qubit_frequency": ExportField(("clock_freqs", "f01"), Unit.GHz, Unit.Hz),
    "readout_frequency": ExportField(("clock_freqs", "readout"), Unit.GHz, Unit.Hz),
    "pi_amplitude": ExportField(("rxy", "amp180"), Unit.au, Unit.au),
}
"""QDash parameters the exporter writes, and where. Others (T1, T2*) are never exported."""

_AUDIT_FILE: Final = "audit.jsonl"
_FILE_LOCKS: dict[Path, threading.Lock] = {}
_FILE_LOCKS_GUARD: Final = threading.Lock()


def _parameter_value(parameter: Any) -> tuple[Any, str]:
    if isinstance(parameter, ParameterModel):
        return parameter.value, parameter.unit
    if isinstance(parameter, Mapping):
        return parameter.get("value"), str(parameter.get("unit") or "")
    return parameter, ""


def _finite(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Parameter {name!r} has no finite numeric value to export: {value!r}")
    return float(value)


def _dump(document: Mapping[str, Any]) -> bytes:
    # allow_nan keeps the NaN the QuantumDevice writes for unset fields, such as f12.
    return (json.dumps(document, indent=4, allow_nan=True) + "\n").encode("utf-8")


def _digest(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
        return True
    return bool(a == b)


def _get(document: Mapping[str, Any], element: str, path: tuple[str, ...]) -> tuple[bool, Any]:
    node: Any = document.get("elements", {}).get(element)
    for part in path:
        if not isinstance(node, Mapping) or part not in node:
            return False, None
        node = node[part]
    return True, node


def _set(document: dict[str, Any], element: str, path: tuple[str, ...], value: float) -> None:
    elements = document.get("elements")
    node = elements.get(element) if isinstance(elements, dict) else None
    if not isinstance(node, dict):
        raise NativeConfigError(f"The exported quantum device has no element {element!r}")
    for part in path[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            raise NativeConfigError(
                f"Element {element!r} has no {'.'.join(path[:-1])} section to export into"
            )
        node = child
    if path[-1] not in node:
        raise NativeConfigError(
            f"Element {element!r} has no {'.'.join(path)} field; the exporter never adds fields"
        )
    node[path[-1]] = value


class QuantumDeviceExporter:
    """A ``ParamsUpdater`` that writes accepted parameters into a ``quantum_device.json``.

    The first export starts from the backend's configured quantum device; later ones from
    the export file. The export file may be the configured file itself, to write back in
    place.
    """

    def __init__(
        self,
        *,
        source: str | Mapping[str, Any],
        target: Path,
        element_of: Callable[[str], str],
        mode: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Export to ``target``, mapping qids to elements with ``element_of``."""
        self.source = source
        self.target = target.expanduser()
        self.history_dir = self.target.with_name(f"{self.target.name}.history")
        self.element_of = element_of
        self.mode = mode
        self.clock = clock
        with _FILE_LOCKS_GUARD:
            self._lock = _FILE_LOCKS.setdefault(self.target.resolve(), threading.Lock())

    @property
    def file_key(self) -> str:
        """The name QDash records this export file under."""
        return str(self.target)

    def _mapped(self, output_parameters: Mapping[str, Any]) -> dict[str, ExportField]:
        return {name: EXPORT_FIELDS[name] for name in output_parameters if name in EXPORT_FIELDS}

    def target_files(self, output_parameters: dict[str, Any]) -> set[str]:
        """Return the export file when any parameter maps to it."""
        return {self.file_key} if self._mapped(output_parameters) else set()

    def _read_bytes(self) -> bytes | None:
        try:
            return self.target.read_bytes()
        except FileNotFoundError:
            return None

    def _base_document(self) -> dict[str, Any]:
        if self.target.exists():
            return read_json_document(self.target)
        if isinstance(self.source, Mapping):
            return copy.deepcopy(dict(self.source))
        return read_json_document(Path(self.source).expanduser())

    def snapshot(self, qid: str, output_parameters: dict[str, Any]) -> dict[str, bytes | None]:
        """Return the export file's current bytes, ``None`` if it does not exist yet."""
        if not self._mapped(output_parameters):
            return {}
        return {self.file_key: self._read_bytes()}

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        """Export the mapped parameters of ``qid``; return the files changed."""
        return self.apply(qid, output_parameters, ParamsApplyRecord())

    def _native_values(
        self, output_parameters: Mapping[str, Any]
    ) -> dict[str, tuple[ExportField, float, Any, str]]:
        values: dict[str, tuple[ExportField, float, Any, str]] = {}
        for name, spec in self._mapped(output_parameters).items():
            raw, unit = _parameter_value(output_parameters[name])
            native = spec.to_native(_finite(name, raw), unit)
            if not math.isfinite(native):
                # A finite value can overflow in conversion, such as 1e308 GHz in Hz.
                raise ValueError(
                    f"Parameter {name!r} = {raw!r} {unit or spec.unit.value} is not finite "
                    f"in {spec.native_unit.value or 'a.u.'}: {native!r}"
                )
            values[name] = (spec, native, raw, unit or spec.unit.value)
        return values

    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]:
        """Export the mapped parameters of ``qid``, recording what changed in ``record``.

        Raises:
            ValueError: If a value is not finite or its unit cannot be converted.
            NativeConfigError: If the element or a field is missing, or the round trip fails.

        """
        values = self._native_values(output_parameters)
        if not values:
            return set()
        element = self.element_of(qid)
        with self._lock:
            before = self._read_bytes()
            document = self._base_document()
            previous = copy.deepcopy(document)
            undo = ParamsFileUndo(existed=before is not None, previous_data=previous)
            changes: list[dict[str, Any]] = []
            for name, (spec, native, raw, unit) in values.items():
                had, old = _get(document, element, spec.path)
                _set(document, element, spec.path, native)
                undo.fields[_field_key(name, element)] = ParamsFieldUndo(
                    had_value=had, previous=old, written=native
                )
                if not (had and _same(old, native)):
                    changes.append(
                        {
                            "parameter": name,
                            "field": f"elements.{element}.{'.'.join(spec.path)}",
                            "previous": old,
                            "written": native,
                            "qdash_value": raw,
                            "qdash_unit": unit,
                            "native_unit": spec.native_unit.value or "a.u.",
                        }
                    )
            record.files[self.file_key] = undo
            if not changes and before is not None:
                return set()
            data = _dump(document)
            self._write(data)
            try:
                self._check_round_trip(document)
                # An export without its audit record is not an export: if the history cannot
                # be written, the file goes back to what it was.
                self._audit(qid, element, changes, before, data)
            except BaseException:
                self._restore_bytes(before)
                raise
        return {self.file_key}

    def _write(self, data: bytes) -> None:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.target.parent, prefix=f".{self.target.name}.")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            Path(temporary).replace(self.target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def _restore_bytes(self, data: bytes | None) -> None:
        if data is None:
            self.target.unlink(missing_ok=True)
        else:
            self._write(data)

    def _check_round_trip(self, expected: Mapping[str, Any]) -> None:
        reloaded = read_json_document(self.target)
        if _dump(reloaded) != _dump(expected):
            raise NativeConfigError(
                f"The exported quantum device {self.target} did not read back as written"
            )

    def _audit(
        self,
        qid: str,
        element: str,
        changes: list[dict[str, Any]],
        before: bytes | None,
        after: bytes,
    ) -> None:
        now = self.clock()
        stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        digest_after = hashlib.sha256(after).hexdigest()
        version = self.history_dir / f"{stamp}-{digest_after[:12]}.json"
        audit = self.history_dir / _AUDIT_FILE
        created_dir = not self.history_dir.exists()
        # The audit file's size before this export, -1 if it did not exist, None if unread.
        audit_size: int | None = None
        try:
            self.history_dir.mkdir(parents=True, exist_ok=True)
            version.write_bytes(after)
            audit_size = audit.stat().st_size if audit.exists() else -1
            self._append_audit(audit, now, qid, element, changes, before, version, digest_after)
        except BaseException:
            # Leave the history as it was: no version file and no partial audit line.
            with suppress(OSError):
                version.unlink(missing_ok=True)
            if audit_size is not None:
                with suppress(OSError):
                    if audit_size < 0:
                        audit.unlink(missing_ok=True)
                    else:
                        os.truncate(audit, audit_size)
            if created_dir:
                with suppress(OSError):
                    self.history_dir.rmdir()
            raise

    def _append_audit(
        self,
        audit: Path,
        now: datetime,
        qid: str,
        element: str,
        changes: list[dict[str, Any]],
        before: bytes | None,
        version: Path,
        digest_after: str,
    ) -> None:
        entry = {
            "exported_at": now.isoformat(),
            "qid": qid,
            "element": element,
            "mode": self.mode,
            "target": str(self.target),
            "version_file": version.name,
            "sha256_before": _digest(before),
            "sha256_after": digest_after,
            "changes": changes,
        }
        with audit.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, allow_nan=True) + "\n")

    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        """Return the export file if it holds every mapped value of ``qid``, else nothing."""
        values = self._native_values(output_parameters)
        if not values or not self.target.exists():
            return set()
        document = read_json_document(self.target)
        element = self.element_of(qid)
        for spec, native, _raw, _unit in values.values():
            had, current = _get(document, element, spec.path)
            if not had or not _same(current, native):
                return set()
        return {self.file_key}

    def rollback(self, record: ParamsApplyRecord) -> ParamsRollbackResult:
        """Undo the fields ``record`` wrote that still hold what it wrote."""
        undo = record.files.get(self.file_key)
        if undo is None:
            return ParamsRollbackResult()
        with self._lock:
            if not self.target.exists():
                return ParamsRollbackResult(conflicts=tuple(str(key) for key in undo.fields))
            document = read_json_document(self.target)
            restored: list[str] = []
            conflicts: list[str] = []
            for key, field_undo in undo.fields.items():
                name, element = _split_field_key(str(key))
                spec = EXPORT_FIELDS[name]
                had, current = _get(document, element, spec.path)
                if not had or not _same(current, field_undo.written):
                    conflicts.append(str(key))
                    continue
                _set(document, element, spec.path, field_undo.previous)
                restored.append(str(key))
            # The export created the file; remove it only when nothing else changed it since,
            # so a concurrent export's fields are never deleted with it.
            if not undo.existed and not conflicts and _dump(document) == _dump(undo.previous_data):
                self.target.unlink()
                return ParamsRollbackResult(removed_files=(self.file_key,))
            if restored:
                self._write(_dump(document))
            return ParamsRollbackResult(restored=tuple(restored), conflicts=tuple(conflicts))

    def restore(self, snapshot: dict[str, bytes | None]) -> None:
        """Put the export file back as :meth:`snapshot` captured it."""
        if self.file_key not in snapshot:
            return
        with self._lock:
            self._restore_bytes(snapshot[self.file_key])


def _field_key(parameter: str, element: str) -> str:
    return f"{parameter}@{element}"


def _split_field_key(key: str) -> tuple[str, str]:
    parameter, _, element = key.partition("@")
    return parameter, element


@dataclass(frozen=True)
class QuantumDeviceExportCapability(ConfigPersistenceCapability):
    """The backend writes accepted parameters back to a native ``quantum_device.json``.

    The export file is local to the worker, so it is never synced with QDash's
    configuration repository.

    Attributes:
        target: The export file.
        exporter_factory: Builds the exporter QDash uses as the backend's params updater.

    """

    supports_sync: bool = field(default=False, kw_only=True)
    target: str = ""
    exporter_factory: Callable[[], QuantumDeviceExporter] | None = field(
        default=None, compare=False
    )

    @override
    def create_params_updater(self, chip_id: str | None = None) -> QuantumDeviceExporter | None:
        """Return the exporter; the export file does not depend on the chip."""
        return None if self.exporter_factory is None else self.exporter_factory()


__all__ = [
    "EXPORT_FIELDS",
    "ExportField",
    "QuantumDeviceExportCapability",
    "QuantumDeviceExporter",
]
