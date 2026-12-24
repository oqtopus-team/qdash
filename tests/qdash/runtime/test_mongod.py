"""Resolving the official ``mongod``: platforms, verified downloads, safe extraction, cache."""

from __future__ import annotations

import hashlib
import io
import stat
import tarfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.runtime import mongod
from qdash.runtime.mongod import (
    ChecksumMismatchError,
    DataMarker,
    HostPlatform,
    MongodError,
    MongoVersionMismatchError,
    Release,
    UnsafeArchiveError,
    UnsupportedPlatformError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

MAC_ARM = HostPlatform("Darwin", "arm64", {})
UBUNTU_X86 = HostPlatform("Linux", "x86_64", {"ID": "ubuntu", "VERSION_ID": "24.04"})


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(mongod.MONGOD_PATH_ENV, "")
    monkeypatch.delenv(mongod.MONGOD_PATH_ENV)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


def _tar(members: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            archive.addfile(info)
    return buffer.getvalue()


MONGOD_SCRIPT = b"#!/bin/sh\necho 'db version v9.0.8'\n"
GOOD_ARCHIVE = _tar({"mongodb-macos-aarch64--9.0.8/bin/mongod": MONGOD_SCRIPT})


def _release(data: bytes) -> Release:
    return replace(mongod.RELEASES["macos-arm64"], sha256=hashlib.sha256(data).hexdigest())


def _fetcher(data: bytes, calls: list[str]) -> Callable[[str, Path], None]:
    def fetch(url: str, destination: Path) -> None:
        calls.append(url)
        destination.write_bytes(data)

    return fetch


@pytest.mark.parametrize(
    ("host", "target"),
    [
        (MAC_ARM, "macos-arm64"),
        (HostPlatform("Darwin", "x86_64", {}), "macos-x86_64"),
        (UBUNTU_X86, "x86_64-ubuntu2404"),
        (HostPlatform("Linux", "aarch64", {"ID": "ubuntu", "VERSION_ID": "22.04"}),
         "aarch64-ubuntu2204"),
        (HostPlatform("Linux", "x86_64", {"ID": "debian", "VERSION_ID": "12"}), "x86_64-debian12"),
        (HostPlatform("Linux", "x86_64", {"ID": "rocky", "VERSION_ID": "9.4"}), "x86_64-rhel93"),
        (HostPlatform("Linux", "arm64", {"ID": "almalinux", "VERSION_ID": "8.10"}),
         "aarch64-rhel8"),
        (HostPlatform("Linux", "x86_64", {"ID": "amzn", "VERSION_ID": "2023"}),
         "x86_64-amazon2023"),
    ],
)  # fmt: skip
def test_release_target(host: HostPlatform, target: str) -> None:
    assert mongod.release_target(host) == target
    assert target in mongod.RELEASES


@pytest.mark.parametrize(
    "host",
    [
        HostPlatform("Windows", "AMD64", {}),
        HostPlatform("Linux", "x86_64", {"ID": "arch"}),
        HostPlatform("Linux", "x86_64", {"ID": "ubuntu", "VERSION_ID": "20.04"}),
        HostPlatform("Linux", "aarch64", {"ID": "debian", "VERSION_ID": "12"}),
        HostPlatform("Linux", "riscv64", {"ID": "ubuntu", "VERSION_ID": "24.04"}),
        HostPlatform("FreeBSD", "amd64", {}),
    ],
)
def test_unsupported_platforms_name_the_ways_on(host: HostPlatform) -> None:
    with pytest.raises(UnsupportedPlatformError) as exc:
        mongod.release_target(host)
    assert "--mongod-path" in str(exc.value)
    assert "--external" in str(exc.value)


def test_releases_use_the_official_server_and_the_pinned_version() -> None:
    for release in mongod.RELEASES.values():
        assert release.url.startswith("https://fastdl.mongodb.org/")
        assert mongod.MONGODB_VERSION in release.filename
        assert len(release.sha256) == 64


def test_pinned_version_matches_the_compose_example() -> None:
    example = Path(__file__).resolve().parents[3] / ".env.example"
    assert f"MONGO_VERSION={mongod.MONGODB_VERSION}" in example.read_text(encoding="utf-8")


def test_read_os_release(tmp_path: Path) -> None:
    path = tmp_path / "os-release"
    path.write_text("# comment\nID=ubuntu\nVERSION_ID=\"24.04\"\nPRETTY_NAME='Ubuntu'\n")
    assert mongod.read_os_release(path) == {
        "ID": "ubuntu",
        "VERSION_ID": "24.04",
        "PRETTY_NAME": "Ubuntu",
    }
    assert mongod.read_os_release(tmp_path / "missing") == {}


def test_download_is_verified_extracted_and_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(mongod.RELEASES, "macos-arm64", _release(GOOD_ARCHIVE))
    calls: list[str] = []
    first = mongod.resolve_mongod(host=MAC_ARM, fetch=_fetcher(GOOD_ARCHIVE, calls))
    assert first.source == "download"
    assert first.path.read_bytes() == MONGOD_SCRIPT
    assert first.path.stat().st_mode & stat.S_IXUSR
    assert first.path.is_relative_to(tmp_path / "cache" / "qdash" / "mongod" / "9.0.8")

    second = mongod.resolve_mongod(host=MAC_ARM, fetch=_fetcher(b"unused", calls))
    assert second == mongod.ResolvedMongod(first.path, "cache")
    assert len(calls) == 1, "the second resolution works offline from the cache"


def test_checksum_mismatch_is_discarded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setitem(mongod.RELEASES, "macos-arm64", _release(GOOD_ARCHIVE))
    corrupt = GOOD_ARCHIVE[:-8] + b"corrupt!"
    with pytest.raises(ChecksumMismatchError, match="does not match its published SHA-256"):
        mongod.resolve_mongod(host=MAC_ARM, fetch=_fetcher(corrupt, []))
    entry_parent = tmp_path / "cache" / "qdash" / "mongod" / "9.0.8"
    assert not (entry_parent / "macos-arm64").exists()
    assert not list(entry_parent.glob(".download-*")), "the corrupt archive is deleted"


@pytest.mark.parametrize(
    ("members", "links"),
    [
        ({"../evil": b"x"}, None),
        ({"/etc/evil": b"x"}, None),
        ({"pkg/../../evil": b"x"}, None),
        ({"pkg/bin/mongod": b"x"}, {"pkg/escape": "../../outside"}),
        ({"pkg/bin/mongod": b"x"}, {"pkg/abs": "/etc/passwd"}),
    ],
)
def test_unsafe_archives_are_refused(
    tmp_path: Path, members: dict[str, bytes], links: dict[str, str] | None
) -> None:
    archive = tmp_path / "bad.tgz"
    archive.write_bytes(_tar(members, links))
    with pytest.raises(UnsafeArchiveError):
        mongod.extract_archive(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert not (tmp_path.parent / "evil").exists()


def test_links_inside_the_archive_are_allowed(tmp_path: Path) -> None:
    archive = tmp_path / "ok.tgz"
    archive.write_bytes(_tar({"pkg/bin/mongod": b"x"}, {"pkg/bin/alias": "mongod"}))
    mongod.extract_archive(archive, tmp_path / "out")
    assert (tmp_path / "out" / "pkg" / "bin" / "alias").is_symlink()


def test_unsafe_download_leaves_no_cache_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bad = _tar({"../evil": b"x"})
    monkeypatch.setitem(mongod.RELEASES, "macos-arm64", _release(bad))
    with pytest.raises(UnsafeArchiveError):
        mongod.resolve_mongod(host=MAC_ARM, fetch=_fetcher(bad, []))
    assert not (tmp_path / "cache" / "qdash" / "mongod" / "9.0.8" / "macos-arm64").exists()


def test_archive_without_mongod_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    empty = _tar({"pkg/README": b"x"})
    monkeypatch.setitem(mongod.RELEASES, "macos-arm64", _release(empty))
    with pytest.raises(MongodError, match="holds no bin/mongod"):
        mongod.resolve_mongod(host=MAC_ARM, fetch=_fetcher(empty, []))


def _executable(path: Path) -> Path:
    path.write_bytes(MONGOD_SCRIPT)
    path.chmod(0o755)
    return path


def test_override_wins_over_cache_and_download(tmp_path: Path) -> None:
    binary = _executable(tmp_path / "mongod")

    def never(_url: str, _destination: Path) -> None:
        pytest.fail("an override never downloads")

    windows = HostPlatform("Windows", "AMD64", {})
    resolved = mongod.resolve_mongod(str(binary), host=windows, fetch=never)
    assert resolved == mongod.ResolvedMongod(binary.resolve(), "override")


def test_environment_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    binary = _executable(tmp_path / "mongod")
    monkeypatch.setenv(mongod.MONGOD_PATH_ENV, str(binary))
    assert mongod.resolve_mongod(host=MAC_ARM).source == "override"


def test_missing_or_non_executable_override_fails(tmp_path: Path) -> None:
    with pytest.raises(MongodError, match="does not exist"):
        mongod.resolve_mongod(str(tmp_path / "missing"))
    plain = tmp_path / "mongod"
    plain.write_text("x")
    plain.chmod(0o644)
    with pytest.raises(MongodError, match="not executable"):
        mongod.resolve_mongod(str(plain))


def test_mongod_version(tmp_path: Path) -> None:
    binary = _executable(tmp_path / "mongod")
    assert mongod.mongod_version(binary) == (9, 0, 8)
    with pytest.raises(MongodError):
        mongod.parse_version("MongoDB shell version")


def test_data_marker_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "mongo" / mongod.DATA_MARKER_NAME
    assert mongod.read_data_marker(path) is None
    mongod.write_data_marker(path, DataMarker("9.0.8", auth_initialized=True))
    assert mongod.read_data_marker(path) == DataMarker("9.0.8", auth_initialized=True)
    path.write_text("{not json")
    with pytest.raises(MongodError, match="unreadable"):
        mongod.read_data_marker(path)


def test_version_compatibility(tmp_path: Path) -> None:
    dbpath = tmp_path / "db"
    dbpath.mkdir()
    mongod.check_data_compatibility(dbpath, None, (9, 0, 8))
    mongod.check_data_compatibility(dbpath, DataMarker("9.0.2"), (9, 0, 8))
    with pytest.raises(MongoVersionMismatchError, match="never upgrades"):
        mongod.check_data_compatibility(dbpath, DataMarker("8.0.4"), (9, 0, 8))
    with pytest.raises(MongoVersionMismatchError):
        mongod.check_data_compatibility(dbpath, DataMarker("9.0.8"), (9, 1, 0))
    (dbpath / "WiredTiger").write_text("x")
    with pytest.raises(MongoVersionMismatchError, match="did not create"):
        mongod.check_data_compatibility(dbpath, None, (9, 0, 8))


def test_cache_root_defaults_to_home_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    assert mongod.cache_root({"XDG_CACHE_HOME": "/x"}) == Path("/x/qdash/mongod")
    expected = Path("~").expanduser() / ".cache" / "qdash" / "mongod"
    assert mongod.cache_root({}) == expected
