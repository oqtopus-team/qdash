"""Tests for the private, bounded staging of uploaded calibration archives."""

import io
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from qdash.api.services.project_import import archive as archive_module
from qdash.api.services.project_import import staging as staging_module
from qdash.api.services.project_import.staging import ArchiveStagingStore, StagedArchive
from qdash.common.errors import (
    NotFoundError,
    OperationFailedError,
    PayloadTooLargeError,
    ValidationError,
)
from qdash.common.utils.datetime import now
from tests.qdash.api._calibration_archives import build_archive


@pytest.fixture
def store(tmp_path: Path) -> ArchiveStagingStore:
    return ArchiveStagingStore(tmp_path)


def _stage(store: ArchiveStagingStore, **overrides: Any) -> StagedArchive:
    arguments: dict[str, Any] = {
        "project_id": "p1",
        "actor": "alice",
        "actor_user_id": "u1",
        "filename": "../chipA.qdash.zip",
        **overrides,
    }
    if "stream" not in arguments:
        arguments["stream"] = io.BytesIO(build_archive())
    return store.stage(**arguments)


def _load(store: ArchiveStagingStore, archive_id: str, **overrides: Any) -> StagedArchive:
    return store.load(
        **{
            "project_id": "p1",
            "archive_id": archive_id,
            "actor": "alice",
            "actor_user_id": "u1",
            **overrides,
        }
    )


def _files(root: Path) -> list[Path]:
    return sorted((root / "projects" / "p1" / "import-staging").iterdir())


def test_staged_archive_is_private_and_loads_for_its_owner(
    store: ArchiveStagingStore, tmp_path: Path
) -> None:
    staged = _stage(store)

    assert _load(store, staged.archive_id) == staged
    files = _files(tmp_path)
    assert len(files) == 2
    assert {path.stat().st_mode & 0o777 for path in files} == {0o600}
    assert files[0].parent.stat().st_mode & 0o777 == 0o700
    store.delete(project_id="p1", archive_id=staged.archive_id)
    assert not _files(tmp_path)


def test_only_the_owner_can_load(store: ArchiveStagingStore) -> None:
    owned = _stage(store).archive_id
    # A user without an ID, as in older accounts, is identified by name.
    by_name = _stage(store, actor_user_id=None).archive_id

    with pytest.raises(NotFoundError):
        _load(store, owned, actor_user_id="u2")
    with pytest.raises(NotFoundError):
        _load(store, owned, actor_user_id=None)
    with pytest.raises(NotFoundError):
        _load(store, owned, project_id="p2")
    with pytest.raises(NotFoundError):
        _load(store, by_name, actor="bob")
    assert _load(store, by_name).archive_id == by_name


@pytest.mark.parametrize("archive_id", ["", "../x", "0" * 32, "A" * 32, "0" * 31 + "\n"])
def test_unknown_or_unsafe_archive_ids_are_not_found(
    store: ArchiveStagingStore, archive_id: str
) -> None:
    with pytest.raises(NotFoundError):
        _load(store, archive_id)
    store.delete(project_id="p1", archive_id=archive_id)


@pytest.mark.parametrize("project_id", ["..", ".", "a/b", ""])
def test_unsafe_project_ids_are_refused(store: ArchiveStagingStore, project_id: str) -> None:
    with pytest.raises(ValidationError):
        _stage(store, project_id=project_id)


def test_refused_uploads_leave_no_files(
    store: ArchiveStagingStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValidationError):
        _stage(store, stream=io.BytesIO(b"not a zip"))
    monkeypatch.setattr(archive_module, "MAX_ARCHIVE_BYTES", 100)
    stream = io.BytesIO(bytes(10 * 1024 * 1024))
    with pytest.raises(PayloadTooLargeError):
        _stage(store, stream=stream)

    # Reading stops at the limit instead of consuming the whole upload.
    assert 0 < stream.tell() <= 64 * 1024
    assert not _files(tmp_path)


def test_a_file_changed_on_disk_is_not_loaded(store: ArchiveStagingStore, tmp_path: Path) -> None:
    staged = _stage(store)
    path = next(path for path in _files(tmp_path) if path.suffix == ".zip")
    path.write_bytes(path.read_bytes() + b"x")

    with pytest.raises(NotFoundError):
        _load(store, staged.archive_id)


def test_expired_archives_and_leftovers_are_pruned(
    store: ArchiveStagingStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expired = _stage(store).archive_id
    directory = _files(tmp_path)[0].parent
    abandoned = directory / ".upload.tmp"
    recent = directory / ".running.tmp"
    for path in (abandoned, recent):
        path.write_bytes(b"x")
    os.utime(abandoned, (0, 0))
    later = now() + staging_module.STAGED_ARCHIVE_TTL
    os.utime(recent, (later.timestamp(), later.timestamp()))
    monkeypatch.setattr(staging_module, "now", lambda: later + timedelta(seconds=1))

    with pytest.raises(NotFoundError):
        _load(store, expired)

    assert _files(tmp_path) == [recent]


def test_the_oldest_archives_make_room(
    store: ArchiveStagingStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(staging_module, "MAX_STAGED_PER_PROJECT", 2)
    first, second, third = (_stage(store).archive_id for _ in range(3))

    assert len(_files(tmp_path)) == 4
    with pytest.raises(NotFoundError):
        _load(store, first)
    assert _load(store, second).archive_id == second
    assert _load(store, third).archive_id == third


def test_a_refused_upload_evicts_nothing(
    store: ArchiveStagingStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(staging_module, "MAX_STAGED_PER_PROJECT", 2)
    staged = [_stage(store).archive_id for _ in range(2)]

    with pytest.raises(ValidationError):
        _stage(store, actor="bob", actor_user_id="u2", stream=io.BytesIO(b"not a zip"))
    oversized = io.BytesIO(build_archive())
    with monkeypatch.context() as limited:
        limited.setattr(archive_module, "MAX_ARCHIVE_BYTES", 10)
        with pytest.raises(PayloadTooLargeError):
            _stage(store, actor="bob", actor_user_id="u2", stream=oversized)

    assert oversized.tell() > 0
    assert [_load(store, archive_id).archive_id for archive_id in staged] == staged


@pytest.mark.parametrize("linked", ["projects", "projects/p1", "projects/p1/import-staging"])
@pytest.mark.parametrize("target_exists", [True, False])
def test_a_symlinked_staging_directory_is_refused(
    store: ArchiveStagingStore, tmp_path: Path, linked: str, target_exists: bool
) -> None:
    target = tmp_path / "public"
    if target_exists:
        target.mkdir()
    link = tmp_path / linked
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)

    with pytest.raises(OperationFailedError):
        _stage(store)

    # Neither files nor directories appear behind the link.
    assert not target_exists or not list(target.iterdir())
    assert target.exists() is target_exists


def test_an_archive_moved_behind_a_symlink_is_not_loaded(
    store: ArchiveStagingStore, tmp_path: Path
) -> None:
    staged = _stage(store)
    directory = _files(tmp_path)[0].parent
    moved = directory.rename(tmp_path / "public")
    directory.symlink_to(moved)

    with pytest.raises(OperationFailedError):
        _load(store, staged.archive_id)
    store.delete(project_id="p1", archive_id=staged.archive_id)
    assert len(list(moved.iterdir())) == 2


def test_a_symlinked_calibration_root_is_supported(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    link = tmp_path / "link"
    link.symlink_to(root)
    store = ArchiveStagingStore(link)

    staged = _stage(store)

    assert _load(store, staged.archive_id) == staged
    assert len(_files(root)) == 2
