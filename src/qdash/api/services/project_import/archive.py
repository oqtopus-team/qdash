"""The portable calibration snapshot archive: a ZIP file with exactly two JSON members.

``manifest.json`` says where and when the snapshot was exported and holds the digest of
``calibration.json``, which carries one chip's layout and current calibration parameters. An
archive is untrusted input: it is checked from disk, its members are read as data within a
size limit, and nothing is ever extracted to a path it names.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import struct
import zipfile
import zlib
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from qdash.api.services.project_import.archive_models import (
    CalibrationArchiveManifest,
    CalibrationArchivePayload,
    CalibrationArchiveTopology,
    entity_key,
)
from qdash.api.services.project_import.source import ImportSource, LoadedSource
from qdash.common.config.topology import TopologyDefinition, load_topology
from qdash.common.errors import PayloadTooLargeError, ValidationError
from qdash.common.utils.datetime import now
from qdash.datamodel.chip import ChipModel
from qdash.datamodel.system_info import SystemInfoModel

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qdash.api.services.project_import.source import SourceEntities, TargetData
    from qdash.datamodel.project_import import ProjectImportSelectionModel

ARCHIVE_FORMAT = "qdash-calibration-snapshot"
ARCHIVE_FORMAT_VERSION = 1
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024

MANIFEST_NAME = "manifest.json"
CALIBRATION_NAME = "calibration.json"
_MEMBERS = (MANIFEST_NAME, CALIBRATION_NAME)

_DISTRIBUTION = "qdash-app"
_CHUNK = 64 * 1024
_ENCRYPTED = 0x1
_COMPRESSION = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
_END_RECORD_SIZE = 22
_ZIP64_LOCATOR_SIZE = 20
# Two entries need well under 1 KB; a larger directory would only cost memory to parse.
_MAX_DIRECTORY_BYTES = 64 * 1024
# A fixed member time keeps the archive bytes a function of its content.
_MEMBER_TIME = (1980, 1, 1, 0, 0, 0)

_SURROGATE_ESCAPE_RE = re.compile(r"\\u[dD][89a-fA-F]")
_ModelT = TypeVar("_ModelT", bound=BaseModel)


@dataclass(frozen=True)
class CalibrationArchive:
    """A validated archive."""

    manifest: CalibrationArchiveManifest
    payload: CalibrationArchivePayload


def topology_fingerprint(topology: TopologyDefinition) -> str:
    """SHA-256 of the parts of a topology that give qubit and coupling IDs their meaning.

    Covers each qubit's position, the directed couplings, and each MUX's members by slot.
    Names, descriptions, display settings, and the order entries are written in do not count.
    """
    slots = topology.mux_slots()
    definition = {
        "qubits": [
            [qid, position.row, position.col] for qid, position in sorted(topology.qubits.items())
        ],
        "couplings": sorted(topology.couplings),
        "muxes": [
            [mux_id, sorted([slots[qid], qid] for qid in members)]
            for mux_id, members in sorted(topology.muxes.items())
        ],
    }
    encoded = json.dumps(definition, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def archive_topology(topology_id: str | None, size: int) -> CalibrationArchiveTopology:
    """Describe the topology of a chip to export.

    Raises:
        ValidationError: The topology is not available here or does not match the chip size.
    """
    resolved_id, topology = _load_topology(topology_id, size)
    return CalibrationArchiveTopology(
        topology_id=resolved_id,
        num_qubits=topology.num_qubits,
        fingerprint=topology_fingerprint(topology),
    )


def _load_topology(topology_id: str | None, size: int) -> tuple[str, TopologyDefinition]:
    resolved_id = topology_id or f"square-lattice-mux-{size}"
    try:
        topology = load_topology(resolved_id)
    except (FileNotFoundError, ValueError) as exc:
        raise ValidationError(
            f"Topology '{resolved_id}' is not available in this deployment", status_code=422
        ) from exc
    if topology.num_qubits != size:
        raise ValidationError(
            f"The chip size {size} does not match topology '{resolved_id}' with "
            f"{topology.num_qubits} qubits",
            status_code=422,
        )
    return resolved_id, topology


def _require_matching_topology(payload: CalibrationArchivePayload) -> None:
    """Refuse an archive whose chip layout this deployment does not know identically."""
    resolved_id, topology = _load_topology(payload.topology_id, payload.size)
    declared = payload.topology
    if (declared.topology_id, declared.num_qubits, declared.fingerprint) != (
        resolved_id,
        topology.num_qubits,
        topology_fingerprint(topology),
    ):
        raise ValidationError(
            f"Topology '{resolved_id}' of this deployment differs from the one the archive "
            "was exported with",
            status_code=422,
        )
    # A chip stores a coupling row for both directions of each topology edge.
    elements = {str(qid) for qid in topology.qubits}
    for first, second in topology.couplings:
        elements.update((f"{first}-{second}", f"{second}-{first}"))
    unknown = [qid for qid in [*payload.qubits, *payload.couplings] if qid not in elements]
    if unknown:
        raise ValidationError(
            f"'{unknown[0]}' is not a qubit or coupling of topology '{resolved_id}'",
            status_code=422,
        )


def _invalid(detail: str) -> ValidationError:
    return ValidationError(f"The archive is not valid: {detail}", status_code=422)


def _describe(exc: PydanticValidationError) -> str:
    error = exc.errors(include_url=False, include_input=False, include_context=False)[0]
    # Never let a location a response cannot encode turn a refusal into a server error.
    location = ".".join(
        str(part)[:64].encode("utf-8", "backslashreplace").decode("utf-8") for part in error["loc"]
    )
    message = str(error["msg"]).removeprefix("Value error, ")
    return f"{location}: {message}" if location else message


def _require_small_directory(path: Path) -> None:
    """Refuse a file whose central directory is large, before ``zipfile`` parses all of it.

    Reads the end-of-directory record at the end of the file. An archive QDash wrote has no
    comment after it and no ZIP64 records, so neither is accepted.
    """
    tail_size = _END_RECORD_SIZE + _ZIP64_LOCATOR_SIZE
    with path.open("rb") as file:
        size = file.seek(0, io.SEEK_END)
        file.seek(max(0, size - tail_size))
        tail = file.read(tail_size)
    end = tail[-_END_RECORD_SIZE:]
    if len(end) < _END_RECORD_SIZE or not end.startswith(b"PK\x05\x06"):
        raise _invalid("it is not a ZIP file")
    if tail[:-_END_RECORD_SIZE].startswith(b"PK\x06\x07"):
        raise _invalid("ZIP64 files are not supported")
    if int.from_bytes(end[12:16], "little") > _MAX_DIRECTORY_BYTES:
        raise _invalid(f"it must hold only {MANIFEST_NAME} and {CALIBRATION_NAME}")


def _checked_members(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    members: dict[str, zipfile.ZipInfo] = {}
    for info in archive.infolist():
        # ``filename`` is cut at a NUL byte and has separators rewritten; judge the raw name.
        name = info.orig_filename
        shown = repr(name[:64])
        if "\\" in name:
            raise _invalid(f"{shown} has a backslash in its name")
        if name.startswith("/") or ".." in name.split("/"):
            raise _invalid(f"{shown} is not a safe member name")
        if name not in _MEMBERS:
            raise _invalid(f"unexpected member {shown}")
        if name in members:
            raise _invalid(f"duplicate member {shown}")
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise _invalid(f"{shown} is a link")
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise _invalid(f"{shown} is not a regular file")
        if info.flag_bits & _ENCRYPTED:
            raise _invalid(f"{shown} is encrypted")
        if info.compress_type not in _COMPRESSION:
            raise _invalid(f"{shown} uses an unsupported compression method")
        members[name] = info
    for name in _MEMBERS:
        if name not in members:
            raise _invalid(f"{name} is missing")
    return members


def _read_members(path: Path) -> dict[str, bytes]:
    _require_small_directory(path)
    contents: dict[str, bytes] = {}
    total = 0
    try:
        with zipfile.ZipFile(path) as archive:
            for name, info in _checked_members(archive).items():
                data = bytearray()
                with archive.open(info) as member:
                    # The sizes a ZIP file declares are not trusted: count what comes out.
                    while chunk := member.read(_CHUNK):
                        total += len(chunk)
                        if total > MAX_UNCOMPRESSED_BYTES:
                            raise PayloadTooLargeError(
                                "The archive expands to more than "
                                f"{MAX_UNCOMPRESSED_BYTES // 2**20} MB"
                            )
                        data += chunk
                contents[name] = bytes(data)
    except (
        zipfile.BadZipFile,
        zlib.error,
        struct.error,
        EOFError,
        NotImplementedError,
        RuntimeError,
        ValueError,
    ) as exc:
        raise _invalid("the ZIP file is corrupt") from exc
    return contents


def _reject_constant(value: str) -> None:
    msg = f"{value} is not a finite number"
    raise ValueError(msg)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        msg = "an object repeats a key"
        raise ValueError(msg)
    return result


def _require_encodable(text: str, parsed: object) -> None:
    """Refuse a lone surrogate in any key or value.

    JSON can escape one, but neither an error response nor MongoDB can encode it, and pydantic
    does not reject it everywhere. Only text with such an escape needs the full check.
    """
    if _SURROGATE_ESCAPE_RE.search(text) is None:
        return
    try:
        json.dumps(parsed, ensure_ascii=False).encode()
    except UnicodeEncodeError as exc:
        msg = "it holds text that is not valid Unicode"
        raise ValueError(msg) from exc


def _parse_json(name: str, data: bytes) -> dict[str, Any]:
    try:
        text = data.decode("utf-8")
        parsed = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
        _require_encodable(text, parsed)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise _invalid(f"{name} is not valid JSON") from exc
    except ValueError as exc:
        raise _invalid(f"{name}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise _invalid(f"{name} must hold a JSON object")
    return parsed


def _validate(
    name: str, validate: Callable[[dict[str, Any]], _ModelT], data: dict[str, Any]
) -> _ModelT:
    try:
        return validate(data)
    except PydanticValidationError as exc:
        raise _invalid(f"{name}: {_describe(exc)}") from exc


def read_archive(path: Path) -> CalibrationArchive:
    """Validate an archive file completely and return its content.

    Raises:
        PayloadTooLargeError: The members expand past ``MAX_UNCOMPRESSED_BYTES``.
        ValidationError: The file is not a well-formed archive of a supported version, or this
            deployment has no identical topology for its chip.
    """
    contents = _read_members(path)
    raw_manifest = _parse_json(MANIFEST_NAME, contents[MANIFEST_NAME])
    if raw_manifest.get("format") != ARCHIVE_FORMAT:
        raise _invalid("it is not a QDash calibration snapshot")
    if raw_manifest.get("format_version") != ARCHIVE_FORMAT_VERSION:
        raise _invalid(
            "its format version is not supported; this deployment reads version "
            f"{ARCHIVE_FORMAT_VERSION}"
        )
    manifest = _validate(MANIFEST_NAME, CalibrationArchiveManifest.model_validate, raw_manifest)
    calibration = contents[CALIBRATION_NAME]
    if hashlib.sha256(calibration).hexdigest() != manifest.payload_sha256:
        raise _invalid(f"{CALIBRATION_NAME} does not match the manifest's checksum")
    payload = _validate(
        CALIBRATION_NAME,
        CalibrationArchivePayload.model_validate,
        _parse_json(CALIBRATION_NAME, calibration),
    )
    if payload.chip_id != manifest.source_chip_id:
        raise _invalid("the manifest and the calibration data name different chips")
    _require_matching_topology(payload)
    return CalibrationArchive(manifest=manifest, payload=payload)


def build_payload(
    *,
    chip: ChipModel,
    qubits: TargetData,
    couplings: TargetData,
    source_entities: dict[str, str],
) -> CalibrationArchivePayload:
    """The payload of a chip to export, checked by the same rules as an uploaded archive.

    Raises:
        ValidationError: The chip or a selected value could not be imported from the archive.
    """
    topology = archive_topology(chip.topology_id, chip.size)
    try:
        payload = CalibrationArchivePayload(
            chip_id=chip.chip_id,
            size=chip.size,
            topology_id=chip.topology_id or "",
            topology=topology,
            qubits=qubits,
            couplings=couplings,
            source_entities=source_entities,
        )
    except PydanticValidationError as exc:
        raise ValidationError(
            f"The chip cannot be exported: {_describe(exc)}", status_code=422
        ) from exc
    _require_matching_topology(payload)
    return payload


def write_archive(
    payload: CalibrationArchivePayload,
    *,
    source_project_id: str,
    source_namespace: str,
    selection: ProjectImportSelectionModel,
) -> bytes:
    """Serialize a payload and its manifest as an archive.

    Raises:
        PayloadTooLargeError: The archive would exceed the limits an import accepts.
    """
    calibration = _to_json(payload)
    manifest = _to_json(
        CalibrationArchiveManifest(
            format="qdash-calibration-snapshot",
            format_version=1,
            exported_at=now(),
            qdash_version=_qdash_version(),
            source_project_id=source_project_id,
            source_chip_id=payload.chip_id,
            source_namespace=source_namespace,
            selection=selection,
            payload_sha256=hashlib.sha256(calibration).hexdigest(),
        )
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in ((MANIFEST_NAME, manifest), (CALIBRATION_NAME, calibration)):
            info = zipfile.ZipInfo(name, date_time=_MEMBER_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            archive.writestr(info, data)
    content = buffer.getvalue()
    if (
        len(content) > MAX_ARCHIVE_BYTES
        or len(manifest) + len(calibration) > MAX_UNCOMPRESSED_BYTES
    ):
        raise PayloadTooLargeError(
            "The export is larger than an archive may be; select fewer qubits, couplings, or "
            "parameters"
        )
    return content


def _qdash_version() -> str:
    try:
        return version(_DISTRIBUTION)
    except PackageNotFoundError:
        return "unknown"


def _to_json(model: BaseModel) -> bytes:
    return json.dumps(
        model.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()


def archive_source(
    archive: CalibrationArchive, digest: str, *, include_parameters: bool
) -> LoadedSource:
    """A validated archive as the source of an import."""
    manifest, payload = archive.manifest, archive.payload
    entities: SourceEntities = {}
    if include_parameters:
        for target_type, targets in (("qubit", payload.qubits), ("coupling", payload.couplings)):
            for qid, parameters in targets.items():
                for name in parameters:
                    entities[(qid, name)] = payload.source_entities.get(
                        entity_key(target_type, qid, name)
                    )
    return LoadedSource(
        source=ImportSource(
            source_kind="archive",
            source_project_id=manifest.source_project_id,
            source_chip_id=manifest.source_chip_id,
            source_namespace=manifest.source_namespace,
            archive_digest=digest,
            exported_at=manifest.exported_at,
        ),
        chip=ChipModel(
            chip_id=payload.chip_id,
            username="",
            size=payload.size,
            topology_id=payload.topology_id or None,
            installed_at=manifest.exported_at,
            system_info=SystemInfoModel(),
        ),
        targets={
            "qubit": payload.qubits if include_parameters else {},
            "coupling": payload.couplings if include_parameters else {},
        },
        external_entities=entities,
    )
