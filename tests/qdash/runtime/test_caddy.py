"""Resolving the official ``caddy``: platforms, verified downloads, safe extraction, cache."""

from __future__ import annotations

import hashlib
import io
import re
import stat
import tarfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.runtime.binaries import caddy, mongod
from qdash.runtime.binaries.caddy import (
    CaddyError,
    Release,
    ResolvedCaddy,
    UnsupportedPlatformError,
)
from qdash.runtime.instance import SupervisorError

if TYPE_CHECKING:
    from collections.abc import Callable

TARGET = "darwin-arm64"
CADDY_SCRIPT = b"#!/bin/sh\necho 'v2.11.9 h1:abc='\n"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(caddy.CADDY_PATH_ENV, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


@pytest.fixture
def entry(tmp_path: Path) -> Path:
    """The cache entry of ``TARGET``."""
    return tmp_path / "cache" / "qdash" / "caddy" / caddy.CADDY_VERSION / TARGET


def _tar(
    members: dict[str, bytes],
    *,
    links: dict[str, str] | None = None,
    special: tuple[str, bytes] | None = None,
) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            archive.addfile(info)
        if special is not None:
            info = tarfile.TarInfo(special[0])
            info.type = special[1]
            info.linkname = "caddy"
            archive.addfile(info)
    return buffer.getvalue()


GOOD_ARCHIVE = _tar({"LICENSE": b"Apache", "README.md": b"Caddy", "caddy": CADDY_SCRIPT})


def _pin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    release = replace(caddy.RELEASES[TARGET], sha256=hashlib.sha256(data).hexdigest())
    monkeypatch.setitem(caddy.RELEASES, TARGET, release)


def _fetcher(data: bytes, calls: list[str] | None = None) -> mongod.Fetch:
    def fetch(url: str, destination: Path, _cancelled: Callable[[], bool]) -> None:
        if calls is not None:
            calls.append(url)
        destination.write_bytes(data)

    return fetch


@pytest.mark.parametrize(
    ("system", "machine", "target"),
    [
        ("Linux", "x86_64", "linux-amd64"),
        ("Linux", "aarch64", "linux-arm64"),
        ("Darwin", "x86_64", "darwin-amd64"),
        ("Darwin", "arm64", "darwin-arm64"),
    ],
)
def test_release_target(system: str, machine: str, target: str) -> None:
    assert caddy.release_target(system, machine) == target
    assert target in caddy.RELEASES


@pytest.mark.parametrize(
    ("system", "machine"), [("Windows", "AMD64"), ("Linux", "riscv64"), ("FreeBSD", "amd64")]
)
def test_unsupported_platforms_name_the_ways_on(system: str, machine: str) -> None:
    with pytest.raises(UnsupportedPlatformError) as exc:
        caddy.release_target(system, machine)
    for way in ("--caddy-path", "QDASH_CADDY_PATH", "--no-proxy", "--external"):
        assert way in str(exc.value)


def test_releases_use_the_official_release_and_the_pinned_version() -> None:
    base = f"https://github.com/caddyserver/caddy/releases/download/v{caddy.CADDY_VERSION}/"
    for release in caddy.RELEASES.values():
        assert release.url.startswith(f"{base}caddy_{caddy.CADDY_VERSION}_")
        assert re.fullmatch(r"[0-9a-f]{64}", release.sha256)
    assert len({release.sha256 for release in caddy.RELEASES.values()}) == 4


def test_the_pinned_version_is_the_one_of_the_ui_image() -> None:
    dockerfile = Path(__file__).resolve().parents[3] / "ui" / "Dockerfile"
    assert f"FROM caddy:{caddy.CADDY_VERSION}-alpine" in dockerfile.read_text(encoding="utf-8")


def test_download_is_verified_extracted_and_cached(
    monkeypatch: pytest.MonkeyPatch, entry: Path
) -> None:
    _pin(monkeypatch, GOOD_ARCHIVE)
    calls: list[str] = []
    announced: list[Release] = []
    first = caddy.resolve_caddy(
        target=TARGET, fetch=_fetcher(GOOD_ARCHIVE, calls), on_download=announced.append
    )
    assert first == ResolvedCaddy(entry / "caddy", "download")
    assert first.path.read_bytes() == CADDY_SCRIPT
    assert first.path.stat().st_mode & stat.S_IXUSR
    assert (entry / "LICENSE").is_file(), "the licence stays with the binary"
    assert [release.url for release in announced] == calls

    second = caddy.resolve_caddy(target=TARGET, fetch=_fetcher(b"unused", calls))
    assert second == ResolvedCaddy(first.path, "cache")
    assert len(calls) == 1, "the second resolution works offline from the cache"


def test_checksum_mismatch_is_discarded(monkeypatch: pytest.MonkeyPatch, entry: Path) -> None:
    _pin(monkeypatch, GOOD_ARCHIVE)
    with pytest.raises(caddy.ChecksumMismatchError, match="does not match its pinned SHA-256"):
        caddy.resolve_caddy(target=TARGET, fetch=_fetcher(GOOD_ARCHIVE[:-8] + b"corrupt!"))
    assert not entry.exists()
    assert not list(entry.parent.glob(".download-*")), "the corrupt archive is deleted"


@pytest.mark.parametrize(
    "archive",
    [
        _tar({"../evil": b"x"}),
        _tar({"/etc/evil": b"x"}),
        _tar({"caddy": b"x"}, links={"escape": "../outside"}),
        _tar({"caddy": b"x"}, links={"absolute": "/etc/passwd"}),
        _tar({"caddy": b"x"}, special=("hard", tarfile.LNKTYPE)),
        _tar({"caddy": b"x"}, special=("fifo", tarfile.FIFOTYPE)),
        _tar({"caddy": b"x"}, special=("device", tarfile.CHRTYPE)),
    ],
    ids=["parent", "absolute", "link-out", "absolute-link", "hard-link", "fifo", "device"],
)
def test_unsafe_archives_leave_no_cache_entry(
    monkeypatch: pytest.MonkeyPatch, entry: Path, archive: bytes
) -> None:
    _pin(monkeypatch, archive)
    with pytest.raises(caddy.UnsafeArchiveError):
        caddy.resolve_caddy(target=TARGET, fetch=_fetcher(archive))
    assert not entry.exists()
    assert not list(entry.parent.glob(".download-*"))


@pytest.mark.parametrize(
    "archive",
    [_tar({"README.md": b"x"}), _tar({"real": b"x"}, links={"caddy": "real"})],
    ids=["missing", "link"],
)
def test_an_archive_without_a_caddy_binary_is_refused(
    monkeypatch: pytest.MonkeyPatch, entry: Path, archive: bytes
) -> None:
    _pin(monkeypatch, archive)
    with pytest.raises(CaddyError, match="holds no caddy binary"):
        caddy.resolve_caddy(target=TARGET, fetch=_fetcher(archive))
    assert not entry.exists()


def _executable(path: Path, script: bytes = CADDY_SCRIPT) -> Path:
    path.write_bytes(script)
    path.chmod(0o755)
    return path


def test_the_option_wins_over_the_environment_and_the_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    option = _executable(tmp_path / "option")
    environment = _executable(tmp_path / "environment")
    monkeypatch.setenv(caddy.CADDY_PATH_ENV, str(environment))

    def never(_url: str, _destination: Path, _cancelled: Callable[[], bool]) -> None:
        pytest.fail("an override never downloads")

    assert caddy.resolve_caddy(str(option), fetch=never) == ResolvedCaddy(option, "override")
    assert caddy.resolve_caddy(fetch=never) == ResolvedCaddy(environment, "override")


def test_a_missing_or_non_executable_override_names_its_origin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(CaddyError, match=r"--caddy-path .* does not exist"):
        caddy.resolve_caddy(str(tmp_path / "missing"))
    plain = tmp_path / "caddy"
    plain.write_text("x")
    plain.chmod(0o644)
    monkeypatch.setenv(caddy.CADDY_PATH_ENV, str(plain))
    with pytest.raises(CaddyError, match=r"QDASH_CADDY_PATH .* is not executable"):
        caddy.resolve_caddy()


def test_an_override_that_cannot_be_expanded_is_a_caddy_error() -> None:
    with pytest.raises(CaddyError, match=r"--caddy-path ~no-such-account-qdash/caddy .*home"):
        caddy.resolve_caddy("~no-such-account-qdash/caddy")
    with pytest.raises(CaddyError, match=r"--caddy-path .* cannot be read \(ValueError\)"):
        caddy.resolve_caddy("/a\0b")
    with pytest.raises(CaddyError, match=r"--caddy-path .*(cannot be read|does not exist)"):
        caddy.resolve_caddy("/" + "a" * 5000)


def test_caddy_version(tmp_path: Path) -> None:
    assert caddy.caddy_version(_executable(tmp_path / "caddy")) == "2.11.9"
    custom = _executable(tmp_path / "custom", b"#!/bin/sh\necho '(devel)'\n")
    assert caddy.caddy_version(custom) == "(devel)", "a build the user chose is not refused"
    broken = _executable(tmp_path / "broken", b"#!/bin/sh\nexit 3\n")
    with pytest.raises(CaddyError, match="exited with status 3"):
        caddy.caddy_version(broken)


def test_http_failures_name_the_caddy_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import httpx

    def refused(*_args: object, **_kwargs: object) -> object:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "stream", refused)
    with pytest.raises(CaddyError, match=r"could not download .*ConnectError") as exc:
        caddy.download("https://github.com/x.tar.gz", tmp_path / "x", lambda: False)
    assert "--caddy-path or --no-proxy" in str(exc.value)
    assert "--mongod-path" not in str(exc.value)


def test_a_cancelled_download_leaves_no_cache_entry(
    monkeypatch: pytest.MonkeyPatch, entry: Path
) -> None:
    asked: list[bool] = []

    def cancelled() -> bool:
        asked.append(True)
        return len(asked) > 1

    def interrupted(
        _url: str, destination: Path, stop: Callable[[], bool], *, path_option: str
    ) -> None:
        assert path_option
        destination.write_bytes(GOOD_ARCHIVE[:10])
        assert stop()
        raise mongod.DownloadCancelledError("the download was cancelled")

    monkeypatch.setattr(mongod, "download", interrupted)
    with pytest.raises(caddy.DownloadCancelledError, match="cancelled"):
        caddy.resolve_caddy(target=TARGET, cancelled=cancelled)
    assert not entry.exists()
    assert not list(entry.parent.glob(".download-*")), "the partial archive is deleted"


def test_cancel_while_another_process_downloads(entry: Path) -> None:
    from filelock import FileLock

    entry.parent.mkdir(parents=True)
    other = FileLock(str(entry.parent / f"{TARGET}.lock"), thread_local=False)
    other.acquire()
    asked: list[bool] = []

    def cancelled() -> bool:
        asked.append(True)
        return len(asked) > 2

    try:
        with pytest.raises(caddy.DownloadCancelledError, match="waiting for another download"):
            caddy.resolve_caddy(target=TARGET, cancelled=cancelled)
    finally:
        other.release()


def test_errors_are_startup_failures_of_the_instance() -> None:
    """``run_local_server`` reports a SupervisorError and exits 1 instead of a traceback."""
    assert issubclass(CaddyError, SupervisorError)


def test_cache_root_is_beside_the_mongod_cache() -> None:
    assert caddy.cache_root({"XDG_CACHE_HOME": "/x"}) == Path("/x/qdash/caddy")
