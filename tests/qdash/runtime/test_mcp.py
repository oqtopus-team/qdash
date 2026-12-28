"""Resolving ``qdash-mcp``: versions, platforms, verified downloads, safe extraction, cache."""

from __future__ import annotations

import hashlib
import io
import stat
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.runtime import version
from qdash.runtime.binaries import mcp, mongod
from qdash.runtime.binaries.mcp import McpError, Release, ResolvedMcp, UnsupportedPlatformError
from qdash.runtime.instance import SupervisorError

if TYPE_CHECKING:
    from collections.abc import Callable

TARGET = "darwin-arm64"
VERSION = "1.12.0"
RELEASE = Release("qdash-mcp", VERSION, TARGET)
MCP_SCRIPT = b"#!/bin/sh\necho '1.12.0'\n"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(mcp.MCP_PATH_ENV, raising=False)
    monkeypatch.delenv(mcp.MCP_VERSION_ENV, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(version, "qdash_version", lambda: VERSION)


@pytest.fixture
def entry(tmp_path: Path) -> Path:
    """The cache entry of ``RELEASE``."""
    return tmp_path / "cache" / "qdash" / "mcp" / VERSION / TARGET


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
            info.linkname = "qdash-mcp"
            archive.addfile(info)
    return buffer.getvalue()


GOOD_ARCHIVE = _tar({"qdash-mcp": MCP_SCRIPT})


def _fetcher(
    data: bytes, calls: list[str] | None = None, *, checksums: str | None = None
) -> mongod.Fetch:
    """A release that serves ``data`` and, unless ``checksums`` is given, its true SHA-256."""
    published = checksums
    if published is None:
        published = f"{hashlib.sha256(data).hexdigest()}  {RELEASE.filename}\n"

    def fetch(url: str, destination: Path, _cancelled: Callable[[], bool]) -> None:
        if calls is not None:
            calls.append(url)
        content = published.encode() if url == RELEASE.checksums_url else data
        destination.write_bytes(content)

    return fetch


def _never(_url: str, _destination: Path, _cancelled: Callable[[], bool]) -> None:
    pytest.fail("nothing is downloaded")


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
    assert mcp.release_target(system, machine) == target
    assert target in mcp.TARGETS


@pytest.mark.parametrize(
    ("system", "machine"), [("Windows", "AMD64"), ("Linux", "riscv64"), ("FreeBSD", "amd64")]
)
def test_unsupported_platforms_name_the_ways_on(system: str, machine: str) -> None:
    with pytest.raises(UnsupportedPlatformError) as exc:
        mcp.release_target(system, machine)
    for way in (
        "--mcp-path",
        "QDASH_MCP_PATH",
        "--no-mcp",
        "bun packages/qdash-mcp/scripts/build-binary.ts",
    ):
        assert way in str(exc.value)


def test_a_release_names_its_github_assets() -> None:
    base = "https://github.com/oqtopus-team/qdash/releases/download/v1.12.0/"
    assert RELEASE.url == f"{base}qdash-mcp_1.12.0_darwin-arm64.tar.gz"
    assert RELEASE.checksums_url == f"{base}qdash-mcp_1.12.0_checksums.txt"


def test_the_release_workflow_builds_every_target() -> None:
    import yaml

    path = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "release.yaml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["mcp-binary"]["strategy"]["matrix"]["include"]
    assert sorted(item["target"] for item in matrix) == sorted(mcp.TARGETS)


@pytest.mark.parametrize("installed", ["1.12.0", "v1.12.0"])
def test_the_version_is_that_of_the_installed_qdash(
    monkeypatch: pytest.MonkeyPatch, installed: str
) -> None:
    monkeypatch.setattr(version, "qdash_version", lambda: installed)
    assert mcp.release_version({}) == "1.12.0"
    assert mcp.release_version({"QDASH_MCP_VERSION": " v1.13.1 "}) == "1.13.1"


@pytest.mark.parametrize(
    "installed", ["unknown", "0.0.0", "1.12.0b1", "1.12.1.dev3+gabc", "1.12.0+local"]
)
def test_a_build_without_a_release_names_the_ways_on(
    monkeypatch: pytest.MonkeyPatch, entry: Path, installed: str
) -> None:
    monkeypatch.setattr(version, "qdash_version", lambda: installed)
    with pytest.raises(mcp.UnreleasedVersionError) as exc:
        mcp.resolve_mcp(target=TARGET, fetch=_never)
    for way in (
        installed,
        "--mcp-path",
        "QDASH_MCP_PATH",
        "--no-mcp",
        "bun packages/qdash-mcp/scripts/build-binary.ts",
    ):
        assert way in str(exc.value)
    assert not entry.exists()


@pytest.mark.parametrize("value", ["latest", "../../evil", "1.12", "1.12.0b1"])
def test_a_version_variable_that_names_no_release_is_refused(value: str) -> None:
    with pytest.raises(McpError, match="QDASH_MCP_VERSION must be") as exc:
        mcp.release_version({"QDASH_MCP_VERSION": value})
    assert not isinstance(exc.value, mcp.UnreleasedVersionError), "a start does not go on"


def test_download_is_verified_extracted_and_cached(entry: Path) -> None:
    calls: list[str] = []
    announced: list[Release] = []
    first = mcp.resolve_mcp(
        target=TARGET, fetch=_fetcher(GOOD_ARCHIVE, calls), on_download=announced.append
    )
    assert first == ResolvedMcp(entry / "qdash-mcp", "download")
    assert first.path.read_bytes() == MCP_SCRIPT
    assert first.path.stat().st_mode & stat.S_IXUSR
    assert announced == [RELEASE]
    assert calls == [RELEASE.checksums_url, RELEASE.url]

    second = mcp.resolve_mcp(target=TARGET, fetch=_never)
    assert second == ResolvedMcp(first.path, "cache"), "later starts work offline"


def test_a_link_in_the_cache_is_replaced_by_the_verified_binary(
    entry: Path, tmp_path: Path
) -> None:
    other = _executable(tmp_path / "other", b"#!/bin/sh\necho unverified\n")
    entry.mkdir(parents=True)
    (entry / "qdash-mcp").symlink_to(other)
    resolved = mcp.resolve_mcp(target=TARGET, fetch=_fetcher(GOOD_ARCHIVE))
    assert resolved == ResolvedMcp(entry / "qdash-mcp", "download")
    assert not resolved.path.is_symlink()
    assert resolved.path.read_bytes() == MCP_SCRIPT
    assert other.read_bytes() == b"#!/bin/sh\necho unverified\n", "the link's target is untouched"


def test_checksum_mismatch_is_discarded(entry: Path) -> None:
    published = f"{'0' * 64}  {RELEASE.filename}\n"
    with pytest.raises(mcp.ChecksumMismatchError, match="does not match its published SHA-256"):
        mcp.resolve_mcp(target=TARGET, fetch=_fetcher(GOOD_ARCHIVE, checksums=published))
    assert not entry.exists()
    assert not list(entry.parent.glob(".download-*")), "the corrupt archive is deleted"


@pytest.mark.parametrize(
    "checksums",
    [
        "",
        f"{'0' * 64}  qdash-mcp_1.12.0_linux-amd64.tar.gz\n",
        f"{'0' * 64}  other-{RELEASE.filename}\n",
        f"not-a-digest  {RELEASE.filename}\n",
    ],
    ids=["empty", "other-target", "other-name", "no-digest"],
)
def test_an_archive_without_a_published_checksum_is_not_downloaded(
    entry: Path, checksums: str
) -> None:
    calls: list[str] = []
    with pytest.raises(McpError, match=f"lists no SHA-256 for {RELEASE.filename}"):
        mcp.resolve_mcp(target=TARGET, fetch=_fetcher(GOOD_ARCHIVE, calls, checksums=checksums))
    assert calls == [RELEASE.checksums_url]
    assert not entry.exists()


def test_binary_mode_checksum_lines_are_read(tmp_path: Path) -> None:
    path = tmp_path / "checksums.txt"
    path.write_text(f"{'1' * 64} *other\n{'2' * 64} *{RELEASE.filename}\n", encoding="utf-8")
    assert mcp.published_sha256(path, RELEASE.filename) == "2" * 64


@pytest.mark.parametrize(
    "archive",
    [
        _tar({"../evil": b"x"}),
        _tar({"/etc/evil": b"x"}),
        _tar({"qdash-mcp": b"x"}, links={"escape": "../outside"}),
        _tar({"qdash-mcp": b"x"}, links={"absolute": "/etc/passwd"}),
        _tar({"qdash-mcp": b"x"}, special=("hard", tarfile.LNKTYPE)),
        _tar({"qdash-mcp": b"x"}, special=("fifo", tarfile.FIFOTYPE)),
        _tar({"qdash-mcp": b"x"}, special=("device", tarfile.CHRTYPE)),
    ],
    ids=["parent", "absolute", "link-out", "absolute-link", "hard-link", "fifo", "device"],
)
def test_unsafe_archives_leave_no_cache_entry(entry: Path, archive: bytes) -> None:
    with pytest.raises(mcp.UnsafeArchiveError):
        mcp.resolve_mcp(target=TARGET, fetch=_fetcher(archive))
    assert not entry.exists()
    assert not list(entry.parent.glob(".download-*"))


@pytest.mark.parametrize(
    "archive",
    [_tar({"README.md": b"x"}), _tar({"real": b"x"}, links={"qdash-mcp": "real"})],
    ids=["missing", "link"],
)
def test_an_archive_without_the_binary_is_refused(entry: Path, archive: bytes) -> None:
    with pytest.raises(McpError, match="holds no qdash-mcp binary"):
        mcp.resolve_mcp(target=TARGET, fetch=_fetcher(archive))
    assert not entry.exists()


def _executable(path: Path, script: bytes = MCP_SCRIPT) -> Path:
    path.write_bytes(script)
    path.chmod(0o755)
    return path


def test_the_option_wins_over_the_environment_and_the_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    option = _executable(tmp_path / "option")
    environment = _executable(tmp_path / "environment")
    monkeypatch.setenv(mcp.MCP_PATH_ENV, str(environment))
    monkeypatch.setattr(version, "qdash_version", lambda: "unknown")
    assert mcp.resolve_mcp(str(option), fetch=_never) == ResolvedMcp(option, "override")
    assert mcp.resolve_mcp(fetch=_never) == ResolvedMcp(environment, "override")


def test_a_missing_or_non_executable_override_names_its_origin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(McpError, match=r"--mcp-path .* does not exist"):
        mcp.resolve_mcp(str(tmp_path / "missing"))
    plain = tmp_path / "qdash-mcp"
    plain.write_text("x")
    plain.chmod(0o644)
    monkeypatch.setenv(mcp.MCP_PATH_ENV, str(plain))
    with pytest.raises(mcp.InvalidMcpPathError, match=r"QDASH_MCP_PATH .* is not executable") as e:
        mcp.resolve_mcp()
    assert str(plain) not in e.value.reason


def test_mcp_version(tmp_path: Path) -> None:
    assert mcp.mcp_version(_executable(tmp_path / "qdash-mcp")) == "1.12.0"
    dev = _executable(tmp_path / "dev", b"#!/bin/sh\necho dev\n")
    assert mcp.mcp_version(dev) == "dev", "a build the user chose is not refused"
    broken = _executable(tmp_path / "broken", b"#!/bin/sh\nexit 3\n")
    with pytest.raises(McpError, match="exited with status 3"):
        mcp.mcp_version(broken)


def test_http_failures_name_the_mcp_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import httpx

    def refused(*_args: object, **_kwargs: object) -> object:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "stream", refused)
    with pytest.raises(McpError, match=r"could not download .*ConnectError") as exc:
        mcp.download("https://github.com/x.tar.gz", tmp_path / "x", lambda: False)
    assert "--mcp-path or --no-mcp" in str(exc.value)
    assert "--mongod-path" not in str(exc.value)


def test_a_cancelled_download_leaves_no_cache_entry(
    monkeypatch: pytest.MonkeyPatch, entry: Path
) -> None:
    def interrupted(
        _url: str, destination: Path, _stop: Callable[[], bool], *, path_option: str
    ) -> None:
        assert path_option
        destination.write_bytes(b"partial")
        raise mongod.DownloadCancelledError("the download was cancelled")

    monkeypatch.setattr(mongod, "download", interrupted)
    with pytest.raises(mcp.DownloadCancelledError, match="cancelled"):
        mcp.resolve_mcp(target=TARGET)
    assert not entry.exists()
    assert not list(entry.parent.glob(".download-*")), "the partial download is deleted"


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
        with pytest.raises(mcp.DownloadCancelledError, match="waiting for another download"):
            mcp.resolve_mcp(target=TARGET, cancelled=cancelled)
    finally:
        other.release()


def test_errors_are_startup_failures_of_the_instance() -> None:
    """``run_local_server`` reports a SupervisorError and exits 1 instead of a traceback."""
    assert issubclass(McpError, SupervisorError)


def test_cache_root_is_beside_the_mongod_cache() -> None:
    assert mcp.cache_root({"XDG_CACHE_HOME": "/x"}) == Path("/x/qdash/mcp")
