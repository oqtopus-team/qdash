"""Tests for the validation of untrusted calibration archives."""

import hashlib
import json
import re
import stat
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from qdash.api.services.project_import import archive as archive_module
from qdash.api.services.project_import import archive_models
from qdash.api.services.project_import.archive import (
    read_archive,
    topology_fingerprint,
)
from qdash.api.services.project_import.values import portable_parameter
from qdash.common.config.topology import load_topology
from qdash.common.errors import AppError, PayloadTooLargeError, ValidationError
from tests.qdash.api._calibration_archives import (
    PARAMETER,
    TOPOLOGY,
    altered,
    build_archive,
    pack,
    read_members,
)


def _read(tmp_path: Path, content: bytes) -> archive_module.CalibrationArchive:
    path = tmp_path / "upload"
    path.write_bytes(content)
    return read_archive(path)


def _refused(tmp_path: Path, content: bytes, message: str) -> AppError:
    with pytest.raises(AppError, match=re.escape(message)) as raised:
        _read(tmp_path, content)
    return raised.value


def _members(content: bytes) -> list[tuple[str | zipfile.ZipInfo, bytes]]:
    manifest, calibration = read_members(content)
    return [
        ("manifest.json", json.dumps(manifest).encode()),
        ("calibration.json", json.dumps(calibration).encode()),
    ]


@pytest.mark.parametrize("topology_id", [TOPOLOGY, None])
def test_an_archive_reads_back_what_was_written(tmp_path: Path, topology_id: str | None) -> None:
    archive = _read(tmp_path, build_archive(topology_id))

    assert archive.payload.qubits == {"0": {"f01": PARAMETER}, "1": {}}
    assert archive.payload.couplings == {"0-1": {"fidelity": {"value": None}}}
    assert archive.payload.topology_id == (topology_id or "")
    assert archive.payload.topology.topology_id == TOPOLOGY
    assert archive.manifest.source_namespace == "deployment-a"


@pytest.mark.parametrize("content", [b"", b"PK", b"plain text" * 10])
def test_a_file_that_is_not_a_zip_is_refused(tmp_path: Path, content: bytes) -> None:
    assert _refused(tmp_path, content, "not a ZIP file").status_code == 422


def test_a_damaged_zip_is_refused(tmp_path: Path) -> None:
    content = bytearray(build_archive())
    content[60:90] = bytes(30)

    _refused(tmp_path, bytes(content), "corrupt")
    _refused(tmp_path, build_archive()[-60:], "corrupt")


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("notes.txt", "unexpected member"),
        ("__MACOSX/._manifest.json", "unexpected member"),
        ("folder/", "unexpected member"),
        ("nested/manifest.json", "unexpected member"),
        ("../manifest.json", "not a safe member name"),
        ("/manifest.json", "not a safe member name"),
        ("..\\manifest.json", "backslash"),
    ],
)
def test_members_other_than_the_two_files_are_refused(
    tmp_path: Path, name: str, message: str
) -> None:
    _refused(tmp_path, pack([*_members(build_archive()), (name, b"")]), message)


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_duplicate_and_missing_members_are_refused(tmp_path: Path) -> None:
    members = _members(build_archive())

    _refused(tmp_path, pack([*members, members[0]]), "duplicate member")
    _refused(tmp_path, pack(members[:1]), "calibration.json is missing")


def test_a_symlink_member_is_refused(tmp_path: Path) -> None:
    link = zipfile.ZipInfo("calibration.json")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16

    _refused(tmp_path, pack([_members(build_archive())[0], (link, b"/etc/passwd")]), "is a link")


def test_an_encrypted_member_is_refused(tmp_path: Path) -> None:
    content = bytearray(build_archive())
    directory = content.index(b"PK\x01\x02")
    content[directory + 8] |= 0x1

    _refused(tmp_path, bytes(content), "encrypted")


def test_a_zip_with_a_large_directory_is_refused_unparsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = pack([(f"{index:0>200}", b"") for index in range(400)])
    monkeypatch.setattr(archive_module.zipfile, "ZipFile", None)

    _refused(tmp_path, content, "it must hold only")


def test_a_zip_bomb_is_stopped_while_reading(tmp_path: Path) -> None:
    bomb = pack([("manifest.json", b"{}"), ("calibration.json", bytes(51 * 1024 * 1024))])
    assert len(bomb) < 1024 * 1024
    # Understate the size in the central directory: only the bytes read may count.
    entry = bomb.rindex(b"PK\x01\x02")
    understated = bomb[: entry + 24] + (10).to_bytes(4, "little") + bomb[entry + 28 :]

    assert isinstance(_refused(tmp_path, bomb, "more than 50 MB"), PayloadTooLargeError)
    with pytest.raises(AppError):
        _read(tmp_path, understated)


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ({"format": "something-else"}, "not a QDash calibration snapshot"),
        ({"format_version": 2}, "version is not supported"),
        ({"payload_sha256": "0" * 64}, "checksum"),
        ({"source_chip_id": "chipB"}, "different chips"),
        ({"exported_at": "2026-12-01T10:00:00"}, "exported_at"),
        ({"source_namespace": "a b"}, "source_namespace"),
        ({"source_project_id": "a\nb"}, "source_project_id"),
        ({"secret": "x"}, "secret"),
        ({"\ud800": "x"}, "manifest.json: it holds text that is not valid Unicode"),
    ],
)
def test_invalid_manifests_are_refused(
    tmp_path: Path, manifest: dict[str, Any], message: str
) -> None:
    error = _refused(tmp_path, altered(build_archive(), manifest=manifest), message)

    assert isinstance(error, ValidationError)
    assert error.status_code == 422


@pytest.mark.parametrize(
    "calibration",
    [b"{", b"[]", b"\xff", b'{"a": 1, "a": 2}', b'{"a": NaN}', b"[" * 200_000],
)
def test_malformed_json_is_refused(tmp_path: Path, calibration: bytes) -> None:
    manifest, _ = read_members(build_archive())
    manifest["payload_sha256"] = hashlib.sha256(calibration).hexdigest()
    content = pack(
        [("manifest.json", json.dumps(manifest).encode()), ("calibration.json", calibration)]
    )

    _refused(tmp_path, content, "calibration.json")


def _set_parameter(**fields: Any) -> Callable[[dict[str, Any]], object]:
    return lambda data: data["qubits"]["0"]["f01"].update(fields)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_set_parameter(value="NaN"), "qubit 0 f01"),
        (_set_parameter(value="1e9999"), "qubit 0 f01"),
        (_set_parameter(error="inf"), "qubit 0 f01"),
        (_set_parameter(value=True), "qubit 0 f01"),
        (_set_parameter(value=[1]), "qubit 0 f01"),
        (_set_parameter(value=10**400), "too large an integer"),
        (_set_parameter(value=2**64), "too large an integer"),
        (_set_parameter(unit=1), "'unit' must be a string"),
        (_set_parameter(description="x" * 10_001), "'description' must be a string"),
        (_set_parameter(description="\ud800"), "not valid Unicode"),
        (_set_parameter(calibrated_at="yesterday"), "ISO 8601"),
        (_set_parameter(calibrated_at=0), "ISO 8601"),
        (_set_parameter(secret="x"), "unknown field 'secret'"),
        (lambda d: d["qubits"]["0"].update({"a.b": {}}), "invalid parameter name"),
        (lambda d: d["qubits"]["0"].update({"$set": {}}), "invalid parameter name"),
        (lambda d: d["qubits"].update({"00": {}}), "invalid qubit ID"),
        (lambda d: d["qubits"].update({"\ud800": {}}), "not valid Unicode"),
        (lambda d: d["qubits"]["0"].update({"\ud800": {}}), "not valid Unicode"),
        (_set_parameter(**{"\ud800": 1}), "not valid Unicode"),
        (_set_parameter(value="\ud800"), "not valid Unicode"),
        (lambda d: d.update(topology_id="\ud800"), "not valid Unicode"),
        (lambda d: d["source_entities"].update({"qubit:0:f01": "\ud800"}), "not valid Unicode"),
        (lambda d: d["couplings"].update({"0": {}}), "invalid coupling ID"),
        (lambda d: d["qubits"].update({"99": {}}), "not a qubit or coupling"),
        (lambda d: d["couplings"].update({"0-99": {}}), "not a qubit or coupling"),
        (lambda d: d["couplings"].update({"0-15": {}}), "not a qubit or coupling"),
        (lambda d: d["couplings"].update({"0-0": {}}), "not a qubit or coupling"),
        (lambda d: d["source_entities"].update({"qubit:9:x": "e"}), "source_entities"),
        (lambda d: d.update(chip_id="../x"), "chip_id"),
        (lambda d: d.update(users=[]), "users"),
        (lambda d: d.pop("size"), "size"),
    ],
)
def test_invalid_calibration_data_is_refused(
    tmp_path: Path, change: Callable[[dict[str, Any]], object], message: str
) -> None:
    _refused(tmp_path, altered(build_archive(), change=change), message)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(topology_id="not-here"), "not available"),
        (lambda d: d.update(topology_id="../../x"), "not available"),
        (lambda d: d.update(size=64), "does not match topology"),
        (lambda d: d["topology"].update(fingerprint="0" * 64), "differs"),
        (lambda d: d["topology"].update(num_qubits=15), "differs"),
    ],
)
def test_a_missing_or_different_topology_is_refused(
    tmp_path: Path, change: Callable[[dict[str, Any]], object], message: str
) -> None:
    _refused(tmp_path, altered(build_archive(), change=change), message)


def test_more_parameters_than_an_import_may_hold_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = build_archive()
    monkeypatch.setattr(archive_models, "MAX_IMPORT_ITEMS", 1)

    _refused(tmp_path, content, "more than 1 parameters")


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["qubits"].update({f"{index}": {} for index in range(10_001)}),
        lambda d: (
            d["qubits"].update({f"{index}": {} for index in range(6_000)}),
            d["couplings"].update({f"{index}-0": {} for index in range(6_000)}),
        ),
    ],
)
def test_empty_targets_count_toward_a_limit(
    tmp_path: Path, change: Callable[[dict[str, Any]], object]
) -> None:
    _refused(tmp_path, altered(build_archive(), change=change), "more than 10000 qubits")


def test_both_directions_of_an_edge_are_couplings(tmp_path: Path) -> None:
    content = altered(build_archive(), change=lambda d: d["couplings"].update({"1-0": {}}))

    assert set(_read(tmp_path, content).payload.couplings) == {"0-1", "1-0"}


def test_an_export_beyond_the_import_limits_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archive_module, "MAX_UNCOMPRESSED_BYTES", 100)

    with pytest.raises(PayloadTooLargeError):
        build_archive()


def test_topology_fingerprint_covers_layout_but_not_presentation() -> None:
    topology = load_topology(TOPOLOGY)
    fingerprint = topology_fingerprint(topology)
    moved = topology.model_copy(
        update={"qubits": {**topology.qubits, 0: topology.qubits[1], 1: topology.qubits[0]}}
    )

    assert topology_fingerprint(topology.model_copy(update={"name": "renamed"})) == fingerprint
    assert (
        topology_fingerprint(topology.model_copy(update={"couplings": topology.couplings[::-1]}))
        == fingerprint
    )
    assert topology_fingerprint(moved) != fingerprint
    assert topology_fingerprint(topology.model_copy(update={"muxes": {}})) != fingerprint
    assert (
        topology_fingerprint(topology.model_copy(update={"couplings": topology.couplings[1:]}))
        != fingerprint
    )


@pytest.mark.parametrize(
    ("stored", "portable"),
    [
        ("2026-12-01T10:00:00", "2026-12-01T10:00:00+00:00"),
        (datetime(2026, 12, 1, 10, tzinfo=UTC), "2026-12-01T10:00:00+00:00"),
        (
            datetime(2026, 12, 1, 19, tzinfo=timezone(timedelta(hours=9))),
            "2026-12-01T10:00:00+00:00",
        ),
        ("", None),
        (None, None),
    ],
)
def test_portable_times_are_utc_iso_strings(stored: object, portable: str | None) -> None:
    parameter = portable_parameter({"value": 0, "calibrated_at": stored, "figure": "x"})

    assert parameter == {"value": 0, "calibrated_at": portable}


def test_escaped_text_outside_the_basic_plane_is_kept(tmp_path: Path) -> None:
    # json.dumps writes the emoji as a surrogate pair, which is valid.
    content = altered(build_archive(), change=_set_parameter(description="\U0001f600"))

    assert _read(tmp_path, content).payload.qubits["0"]["f01"]["description"] == "\U0001f600"
