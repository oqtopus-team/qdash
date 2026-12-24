"""Explicit export of accepted calibration into versioned, serialized LabOne Q QPUs.

Measuring and analyzing never changes the instruments or the baseline QPU the backend loaded.
Only when ``export_dir`` is configured does the backend offer this exporter, through
``ConfigPersistenceCapability.create_params_updater``, and QDash calls it for results it
accepted. The exporter writes LabOne Q's own serialization, not a QDash format:

- ``<export_dir>/qpu.json`` is the current export, the file a later session (or another LabOne
  Q user) loads with ``laboneq.serializers.load``. It starts as a copy of the baseline.
- ``<export_dir>/versions/qpu-vNNNN.json`` keeps every version ever written, never overwritten.
- ``<export_dir>/audit.jsonl`` records each write, rollback, and restore: the version, the
  quantum element, each native parameter with its previous and new value, the mode, and the
  SHA-256 of the file before and after.
- ``qpu.json.provenance.json`` (and one per version) records the mode that produced the values;
  hardware preflight refuses a QPU exported from emulation, and an exporter refuses to build on
  a current export whose provenance is missing or names another mode, so emulated values are
  never relabeled as measured.

Each write changes only the mapped native parameters of one quantum element; every other
field is preserved as read. The file is written atomically, then read back and compared with
the intended document, and, when LabOne Q is installed, loaded with
``laboneq.serializers.from_dict`` and compared parameter by parameter. A write that fails
verification is undone before the error propagates.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import re
import tempfile
import threading
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from qdash.plugin_sdk import (
    ParamsApplyRecord,
    ParamsFieldUndo,
    ParamsFileUndo,
    ParamsRollbackResult,
)
from qdash_laboneq.backend.documents import LabOneQConfigError
from qdash_laboneq.backend.mapping import native_changes
from qdash_laboneq.backend.preflight import provenance_path, read_provenance
from qdash_laboneq.backend.qpu import QpuDocument, parse_qpu

if TYPE_CHECKING:
    from qdash_laboneq.backend.config import Mode

CURRENT_NAME: Final = "qpu.json"
VERSIONS_DIR: Final = "versions"
AUDIT_NAME: Final = "audit.jsonl"
_VERSION_FILE: Final = re.compile(r"qpu-v(\d{4,})\.json")
_FREQUENCY_PARAMETERS: Final = frozenset({"readout_resonator_frequency", "resonance_frequency_ge"})
_TIME_PARAMETERS: Final = frozenset({"ge_T1", "ge_T2_star"})
_AMPLITUDE_PARAMETERS: Final = frozenset({"ge_drive_amplitude_pi", "ge_drive_amplitude_pi2"})
_EXPORT_LOCK: Final = threading.Lock()

NativeLoader = Callable[[Mapping[str, Any]], Mapping[str, Mapping[str, Any]]]
"""Loads a serialized QPU with LabOne Q and returns each element's parameters by UID."""


@dataclass(frozen=True)
class _Published:
    """The bytes of the current export and of its provenance sidecar; ``None`` if absent."""

    qpu: bytes | None
    provenance: bytes | None


class ExportError(RuntimeError):
    """An export could not be written or did not survive the round trip."""


def laboneq_native_loader() -> NativeLoader | None:
    """Return a loader backed by ``laboneq.serializers``, or ``None`` without LabOne Q."""
    try:
        from laboneq import serializers
    except ImportError:
        return None

    def load(document: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
        qpu: Any = serializers.from_dict(dict(document))
        return {
            element.uid: {
                name: getattr(element.parameters, name)
                for name in dir(element.parameters)
                if not name.startswith("_")
            }
            for element in qpu.quantum_elements
        }

    return load


def check_native_value(name: str, value: float) -> None:
    """Refuse a native value no transmon can have.

    Raises:
        ExportError: If a frequency or time is not positive or an amplitude is outside (0, 1].

    """
    if not math.isfinite(value):
        raise ExportError(f"{name} must be finite, got {value!r}")
    if name in _FREQUENCY_PARAMETERS | _TIME_PARAMETERS and value <= 0:
        raise ExportError(f"{name} must be positive, got {value!r}")
    if name in _AMPLITUDE_PARAMETERS and not 0 < value <= 1:
        raise ExportError(f"{name} must lie in (0, 1] of the output range, got {value!r}")


def _sha256(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temporary).replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temporary).unlink()
        raise


class QpuExporter:
    """Writes accepted parameters into versioned serialized QPUs; a QDash ``ParamsUpdater``."""

    def __init__(
        self,
        export_dir: str | Path,
        *,
        baseline: QpuDocument,
        mode: Mode,
        resolve_uid: Callable[[str], str],
        native_loader: NativeLoader | None = None,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        """Prepare an exporter; nothing is written until the first accepted result.

        Args:
            export_dir: Directory of the exports.
            baseline: The serialized QPU the session loaded, which the first export starts
                from.
            mode: The session's mode, recorded in the provenance of every version.
            resolve_uid: Maps a QDash qid to its quantum element UID.
            native_loader: Loads a serialized QPU with LabOne Q for the round-trip check;
                ``None`` checks the JSON round trip only.
            clock: Current UTC time, injectable for tests.

        """
        self.export_dir = Path(export_dir).expanduser()
        self.baseline = baseline
        self.mode: Mode = mode
        self._resolve_uid = resolve_uid
        self._native_loader = native_loader
        self._clock = clock

    @property
    def current_path(self) -> Path:
        """The current export, which a later session loads."""
        return self.export_dir / CURRENT_NAME

    @property
    def audit_path(self) -> Path:
        """The append-only audit log of the exports."""
        return self.export_dir / AUDIT_NAME

    @contextlib.contextmanager
    def _locked(self) -> Generator[None]:
        """Serialize writers in this process and, with POSIX locks, across processes."""
        with _EXPORT_LOCK:
            self.export_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.export_dir / ".export.lock", os.O_RDWR | os.O_CREAT, 0o666)
            try:
                try:
                    import fcntl
                except ImportError:
                    yield
                    return
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    @property
    def current_provenance_path(self) -> Path:
        """The provenance sidecar of the current export."""
        return provenance_path(self.current_path)

    def _read_pair(self) -> _Published:
        """Return the bytes of the current export and of its provenance, ``None`` if absent."""
        qpu = self.current_path.read_bytes() if self.current_path.is_file() else None
        sidecar = self.current_provenance_path
        return _Published(qpu, sidecar.read_bytes() if sidecar.is_file() else None)

    def _read_current(self) -> tuple[QpuDocument, _Published]:
        published = self._read_pair()
        if published.qpu is None:
            return self.baseline, published
        self._check_current_provenance()
        return parse_qpu(published.qpu.decode("utf-8"), str(self.current_path)), published

    def _check_current_provenance(self) -> None:
        """Refuse to build on an export another mode produced, or one of unknown origin.

        Each write records one mode for the whole document, so merging into an emulation
        export from hardware would relabel its emulated values as measured, and the reverse
        would mix emulated values into a hardware export.

        Raises:
            ExportError: If the current export's provenance is missing, unreadable, or names
                another mode.

        """
        try:
            provenance = read_provenance(self.current_path)
        except LabOneQConfigError as e:
            raise ExportError(f"Cannot check where {self.current_path} came from: {e}") from e
        recorded = None if provenance is None else provenance.get("mode")
        if recorded != self.mode:
            origin = (
                "has no provenance" if recorded is None else f"was exported in {recorded!r} mode"
            )
            raise ExportError(
                f"{self.current_path} {origin}; a {self.mode} session refuses to export into it, "
                f"so values from different modes never share a document. Use another export_dir."
            )

    def _next_version(self) -> int:
        versions = self.export_dir / VERSIONS_DIR
        numbers = [
            int(match.group(1))
            for path in (versions.iterdir() if versions.is_dir() else ())
            if (match := _VERSION_FILE.fullmatch(path.name))
        ]
        return max(numbers, default=0) + 1

    def _audit(self, entry: Mapping[str, Any]) -> None:
        line = json.dumps({"at": self._clock().isoformat(), **entry}, allow_nan=False)
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _changes(
        self, qid: str, output_parameters: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        try:
            mapped = native_changes(output_parameters)
        except ValueError as e:
            raise ExportError(f"Cannot export the accepted parameters of qid {qid}: {e}") from e
        for native_name, (_, value) in mapped.items():
            check_native_value(native_name, value)
        return self._resolve_uid(qid), {name: value for name, (_, value) in mapped.items()}

    def _verify_document(self, expected: QpuDocument) -> None:
        written = parse_qpu(self.current_path.read_text(encoding="utf-8"), str(self.current_path))
        if written.document != expected.document:
            raise ExportError(f"{self.current_path} does not read back as the document written")
        if self._native_loader is None:
            return
        try:
            loaded = self._native_loader(written.document)
        except Exception as e:
            raise ExportError(f"LabOne Q cannot load {self.current_path}: {e}") from e
        for uid, element in expected.elements.items():
            native = loaded.get(uid)
            if native is None:
                raise ExportError(f"LabOne Q lost quantum element {uid} of {self.current_path}")
            for name, value in element.parameters.items():
                numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
                if numeric and native.get(name) != value:
                    raise ExportError(
                        f"LabOne Q reads {uid}.{name} of {self.current_path} as "
                        f"{native.get(name)!r}, not {value!r}"
                    )

    def _write(
        self,
        document: QpuDocument,
        previous: _Published,
        entry: Mapping[str, Any],
    ) -> int:
        """Write ``document`` as the next version and the current export, verified.

        The export and its provenance are published as a pair: the provenance first, so the
        export is never visible without the mode that produced it, then the export, the
        verification, and the audit entry. If any step after the version file's exclusive
        creation fails, writing that file included, the previous pair is put back and the new
        version removed before the error propagates. Returns the version number.
        """
        version = self._next_version()
        data = document.to_json().encode("utf-8")
        version_path = self.export_dir / VERSIONS_DIR / f"qpu-v{version:04d}.json"
        provenance = json.dumps(
            {
                "mode": self.mode,
                "version": version,
                "baseline": self.baseline.source,
                "laboneq_creator": document.creator,
                "sha256": _sha256(data),
            }
        ).encode()
        version_path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive create: a version file that already exists is never touched, and one this
        # call created is removed again by the recovery below.
        handle = version_path.open("xb")
        try:
            with handle:
                handle.write(data)
            _atomic_write(provenance_path(version_path), provenance)
            _atomic_write(self.current_provenance_path, provenance)
            _atomic_write(self.current_path, data)
            self._verify_document(document)
            # Inside the recovery: an update whose audit entry is missing is not published.
            self._audit(
                {
                    **entry,
                    "version": version,
                    "file": str(version_path),
                    "sha256_before": _sha256(previous.qpu),
                    "sha256_after": _sha256(data),
                    "mode": self.mode,
                    "native_verified": self._native_loader is not None,
                }
            )
        except BaseException:
            try:
                self._put_back(previous)
            finally:
                version_path.unlink(missing_ok=True)
                provenance_path(version_path).unlink(missing_ok=True)
                with contextlib.suppress(Exception):
                    self._audit({**entry, "event": "write_failed", "version": version})
            raise
        return version

    def _put_back(self, previous: _Published) -> None:
        """Put the export and its provenance back to ``previous``, removing absent ones.

        The export goes first when it is removed and last when it is written, so it is never
        left without the provenance that belongs to it.
        """
        if previous.qpu is None:
            self.current_path.unlink(missing_ok=True)
        if previous.provenance is None:
            self.current_provenance_path.unlink(missing_ok=True)
        else:
            _atomic_write(self.current_provenance_path, previous.provenance)
        if previous.qpu is not None:
            _atomic_write(self.current_path, previous.qpu)

    def target_files(self, output_parameters: dict[str, Any]) -> set[str]:
        """Return the current export if any output maps to a native parameter."""
        try:
            mapped = native_changes(output_parameters)
        except ValueError:
            mapped = {"invalid": ("", 0.0)}
        return {str(self.current_path)} if mapped else set()

    def snapshot(self, qid: str, output_parameters: dict[str, Any]) -> dict[str, bytes | None]:
        """Return the bytes of the current export and of its provenance.

        Either is ``None`` while it does not exist. :meth:`restore` puts both back together,
        so a restored export never carries the provenance of another version.
        """
        del qid
        if not self.target_files(output_parameters):
            return {}
        with self._locked():
            published = self._read_pair()
        return {
            str(self.current_path): published.qpu,
            str(self.current_provenance_path): published.provenance,
        }

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        """Export the accepted outputs of ``qid``; returns the files changed."""
        return self.apply(qid, output_parameters, ParamsApplyRecord())

    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]:
        """Export the accepted outputs of ``qid``, recording what changed in ``record``.

        Raises:
            ExportError: If an output cannot be converted, a value is implausible, or the
                written file fails verification.
            LabOneQConfigError: If ``qid`` has no quantum element.

        """
        uid, changes = self._changes(qid, output_parameters)
        if not changes:
            return set()
        with self._locked():
            current, previous = self._read_current()
            element = current.element(uid)
            unchanged = all(element.parameters.get(k) == v for k, v in changes.items())
            # Without an export yet, write one even for the baseline's values, so the accepted
            # result exists as an export that verify() and a later session can read.
            if unchanged and previous.qpu is not None:
                return set()
            updated = current.with_parameters(uid, changes)
            undo = ParamsFileUndo(
                existed=previous.qpu is not None,
                previous_data={"element": uid},
                fields={
                    name: ParamsFieldUndo(
                        had_value=name in element.parameters,
                        previous=element.parameters.get(name),
                        written=value,
                    )
                    for name, value in changes.items()
                },
            )
            record.files[str(self.current_path)] = undo
            self._write(
                updated,
                previous,
                {
                    "event": "export",
                    "qid": qid,
                    "element": uid,
                    "changes": {
                        name: {"previous": element.parameters.get(name), "new": value}
                        for name, value in changes.items()
                    },
                },
            )
        return {str(self.current_path)}

    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        """Return the current export if it holds the accepted outputs of ``qid``.

        Raises:
            ExportError: If there is no export, or a native parameter differs from the accepted
                value.

        """
        uid, changes = self._changes(qid, output_parameters)
        if not changes:
            return set()
        current, published = self._read_current()
        if published.qpu is None:
            raise ExportError(f"{self.current_path} does not exist; nothing was exported")
        element = current.element(uid)
        for name, value in changes.items():
            if element.parameters.get(name) != value:
                raise ExportError(
                    f"{self.current_path} holds {uid}.{name}={element.parameters.get(name)!r}, "
                    f"not the accepted {value!r}"
                )
        return {str(self.current_path)}

    def rollback(self, record: ParamsApplyRecord) -> ParamsRollbackResult:
        """Undo the fields ``record`` wrote that nobody changed since, as a new version."""
        restored: list[str] = []
        conflicts: list[str] = []
        removed: list[str] = []
        with self._locked():
            for path, undo in record.files.items():
                if Path(path) != self.current_path:
                    conflicts.append(path)
                    continue
                current, previous = self._read_current()
                uid = str(undo.previous_data["element"])
                element = current.element(uid)
                changes: dict[str, Any] = {}
                for name, field_undo in undo.fields.items():
                    if element.parameters.get(str(name)) == field_undo.written:
                        changes[str(name)] = field_undo.previous
                        restored.append(f"{uid}.{name}")
                    else:
                        conflicts.append(f"{uid}.{name}")
                if not changes:
                    continue
                reverted = current.with_parameters(uid, changes)
                if (
                    not undo.existed
                    and not conflicts
                    and reverted.document == self.baseline.document
                ):
                    self._put_back(_Published(None, None))
                    self._audit({"event": "rollback", "element": uid, "removed": path})
                    removed.append(path)
                    continue
                self._write(
                    reverted,
                    previous,
                    {"event": "rollback", "element": uid, "restored": sorted(changes)},
                )
        return ParamsRollbackResult(
            restored=tuple(restored), removed_files=tuple(removed), conflicts=tuple(conflicts)
        )

    def restore(self, snapshot: dict[str, bytes | None]) -> None:
        """Put the current export and its provenance back to a :meth:`snapshot`, together.

        Raises:
            LabOneQConfigError: If the snapshot names a file this exporter does not publish.

        """
        known = {str(self.current_path), str(self.current_provenance_path)}
        unknown = sorted(set(snapshot) - known)
        if unknown:
            raise LabOneQConfigError(f"{unknown[0]} is not this exporter's current export")
        if not snapshot:
            return
        # A snapshot without the provenance entry predates the export or holds none of it.
        restored = _Published(
            snapshot.get(str(self.current_path)),
            snapshot.get(str(self.current_provenance_path)),
        )
        with self._locked():
            self._put_back(restored)
            self._audit({"event": "restore", "sha256_after": _sha256(restored.qpu)})
