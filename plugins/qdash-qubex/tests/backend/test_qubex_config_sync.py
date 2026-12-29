"""Qubex writes and selects the files QDash pushes to the configuration repository."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from qdash_qubex.backend import capabilities
from qdash_qubex.backend.capabilities import QubexConfigSync
from qdash_qubex.config.paths import QubexPaths

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> MagicMock:
    """The calibration note store of a process whose Qubex tree is ``tmp_path``."""
    store = MagicMock()
    services = MagicMock(calibration_notes=store)
    monkeypatch.setattr(capabilities, "get_services", lambda: services)
    monkeypatch.setattr(capabilities, "get_qubex_paths", lambda: QubexPaths(tmp_path))
    return store


@pytest.fixture
def params_dir(store: MagicMock, tmp_path: Path) -> Path:
    params_dir = tmp_path / "chip-1" / "params"
    params_dir.mkdir(parents=True)
    for name in ("params.yaml", "drag.yaml", "README.md"):
        (params_dir / name).write_text("a: 1\n", encoding="utf-8")
    return params_dir


def _params(file_names: list[str] | None = None) -> list[str]:
    files = QubexConfigSync().files_for_sync(
        chip_id="chip-1", file_type="all_params", file_names=file_names
    )
    return [path.name for path in files]


def test_the_checkout_is_the_qubex_configuration_directory(
    store: MagicMock, tmp_path: Path
) -> None:
    assert QubexConfigSync().synced_config_root() == tmp_path


def test_the_note_is_the_projects_latest_whoever_wrote_it(store: MagicMock, tmp_path: Path) -> None:
    """A later actor must publish the project's shared note, not their own stale note."""
    note = {"b": {"Q01": 1}, "a": "µ"}
    store.latest_master_note.return_value = note

    files = QubexConfigSync().files_for_sync(
        chip_id="chip-1", file_type="calib_note", project_id="proj-1", username="bob"
    )

    path = tmp_path / "chip-1" / "calibration" / "calib_note.json"
    assert files == (path,)
    assert path.read_text(encoding="utf-8") == json.dumps(
        note, indent=4, ensure_ascii=False, sort_keys=True
    )
    store.latest_master_note.assert_called_once_with(
        project_id="proj-1", chip_id="chip-1", username=None
    )


@pytest.mark.parametrize(
    ("scope", "message"),
    [
        ({"project_id": "proj-1", "username": "bob"}, "for project proj-1"),
        ({"project_id": None, "username": "bob"}, "for user bob"),
    ],
)
def test_a_missing_note_is_reported_and_writes_nothing(
    store: MagicMock, tmp_path: Path, scope: dict[str, Any], message: str
) -> None:
    store.latest_master_note.return_value = None

    with pytest.raises(FileNotFoundError, match=message):
        QubexConfigSync().files_for_sync(chip_id="chip-1", file_type="calib_note", **scope)

    assert list(tmp_path.iterdir()) == []
    username = None if scope["project_id"] else "bob"
    assert store.latest_master_note.call_args.kwargs["username"] == username


@pytest.mark.usefixtures("params_dir")
def test_every_params_yaml_file_is_selected_by_default() -> None:
    assert _params() == ["drag.yaml", "params.yaml"]


@pytest.mark.usefixtures("params_dir")
def test_the_allowlist_selects_existing_files_once(caplog: pytest.LogCaptureFixture) -> None:
    assert _params(["params.yaml", " params.yaml ", "", "gone.yaml"]) == ["params.yaml"]
    assert "gone.yaml" in caplog.text
    assert _params([]) == []


@pytest.mark.usefixtures("params_dir")
@pytest.mark.parametrize("name", ["nested/params.yaml", "../params.yaml", "params.yml"])
def test_the_allowlist_rejects_paths_and_other_file_types(name: str) -> None:
    with pytest.raises(ValueError, match="Invalid params file name"):
        _params([name])


@pytest.mark.usefixtures("store")
def test_a_missing_params_directory_is_reported(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError) as error:
        _params()
    assert str(error.value) == f"Directory not found: {tmp_path / 'chip-1' / 'params'}"


@pytest.mark.usefixtures("params_dir")
def test_an_unknown_file_type_has_no_files() -> None:
    assert QubexConfigSync().files_for_sync(chip_id="chip-1", file_type="wiring") == ()


def _redirect_note(kind: str, checkout: Path, outside: Path) -> None:
    """Make the chip's note path lead somewhere the note must not be written."""
    calibration = checkout / "chip-1" / "calibration"
    if kind == "chip directory outside":
        calibration.parent.symlink_to(outside, target_is_directory=True)
        return
    calibration.parent.mkdir()
    if kind == "calibration directory outside":
        calibration.symlink_to(outside, target_is_directory=True)
        return
    if kind == "calibration directory in .git":
        calibration.symlink_to(checkout / ".git", target_is_directory=True)
        return
    calibration.mkdir()
    targets = {
        "file outside": outside / "secret",
        "new file outside": outside / "new.json",
        "file in .git": checkout / ".git" / "config",
        "another file of the checkout": checkout / "params.yaml",
    }
    (calibration / "calib_note.json").symlink_to(targets[kind])


@pytest.mark.parametrize(
    "kind",
    [
        "chip directory outside",
        "calibration directory outside",
        "calibration directory in .git",
        "file outside",
        "new file outside",
        "file in .git",
        "another file of the checkout",
    ],
)
def test_a_redirected_note_is_refused_before_anything_is_written(
    store: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    checkout, outside = tmp_path / "checkout", tmp_path / "outside"
    for file in (checkout / ".git" / "config", checkout / "params.yaml", outside / "secret"):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("original", encoding="utf-8")
    monkeypatch.setattr(capabilities, "get_qubex_paths", lambda: QubexPaths(checkout))
    store.latest_master_note.return_value = {"a": 1}
    _redirect_note(kind, checkout, outside)
    before = sorted(tmp_path.rglob("*"))

    with pytest.raises(ValueError, match="configuration repository"):
        QubexConfigSync().files_for_sync(
            chip_id="chip-1", file_type="calib_note", project_id="proj-1"
        )

    assert sorted(tmp_path.rglob("*")) == before
    for file in (checkout / ".git" / "config", checkout / "params.yaml", outside / "secret"):
        assert file.read_text(encoding="utf-8") == "original"


def test_a_note_linked_to_another_chips_note_is_refused(store: MagicMock, tmp_path: Path) -> None:
    store.latest_master_note.return_value = {"chip": "a"}
    note_a, note_b = (
        tmp_path / chip / "calibration" / "calib_note.json" for chip in ("chip-a", "chip-b")
    )
    for note in (note_a, note_b):
        note.parent.mkdir(parents=True)
    note_b.write_text('{"chip": "b"}', encoding="utf-8")
    note_a.symlink_to(note_b)

    with pytest.raises(ValueError, match="is a symbolic link"):
        QubexConfigSync().files_for_sync(chip_id="chip-a", file_type="calib_note", project_id="p")

    assert note_b.read_text(encoding="utf-8") == '{"chip": "b"}'
    assert note_a.is_symlink()


def test_a_chip_directory_linked_inside_the_checkout_receives_the_note(
    store: MagicMock, tmp_path: Path
) -> None:
    (tmp_path / "chip-real").mkdir()
    (tmp_path / "chip-1").symlink_to(tmp_path / "chip-real", target_is_directory=True)

    note = tmp_path / "chip-real" / "calibration" / "calib_note.json"
    # The first sync creates the note, and the second replaces the regular file.
    for content in ({"a": 1}, {"a": 2}):
        store.latest_master_note.return_value = content
        QubexConfigSync().files_for_sync(chip_id="chip-1", file_type="calib_note", project_id="p")
        assert json.loads(note.read_text(encoding="utf-8")) == content
