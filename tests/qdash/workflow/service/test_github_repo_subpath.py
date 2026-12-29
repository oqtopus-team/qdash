"""GitHub pushes move the files a backend selects to their paths inside its checkout."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.plugin_sdk import ConfigSyncCapability
from qdash.workflow.service.github import (
    ConfigFileType,
    GitHubIntegration,
    GitHubPushConfig,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from qdash.workflow.service._internal.types import GitHubPushResultsDict

GITHUB = "qdash.workflow.service.github"
TASKS = "qdash.workflow.service._internal.github_tasks"


@dataclass(frozen=True)
class LabSync(ConfigSyncCapability):
    """A backend whose checkout looks nothing like the Qubex tree."""

    root: Path
    files: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    @property
    @override
    def config_root(self) -> Path:
        return self.root

    @override
    def files_for_sync(
        self,
        *,
        chip_id: str,
        file_type: str,
        project_id: str | None = None,
        username: str | None = None,
        file_names: Sequence[str] | None = None,
    ) -> tuple[Path, ...]:
        self.calls.append(
            {
                "chip_id": chip_id,
                "file_type": file_type,
                "project_id": project_id,
                "username": username,
                "file_names": file_names,
            }
        )
        if self.error is not None:
            raise self.error
        return self.files.get(file_type, ())


@dataclass
class Pushes:
    """The Git operations of one push, replaced by mocks."""

    single: MagicMock
    batch: MagicMock
    sync_local: MagicMock


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> Pushes:
    pushes = Pushes(
        single=MagicMock(return_value="aaa111"),
        batch=MagicMock(return_value="bbb222"),
        sync_local=MagicMock(),
    )
    monkeypatch.setattr(f"{TASKS}.push_github", pushes.single)
    monkeypatch.setattr(f"{TASKS}.push_github_batch", pushes.batch)
    monkeypatch.setattr(f"{TASKS}.sync_local_repo", pushes.sync_local)
    return pushes


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    root.mkdir()
    return root


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n", encoding="utf-8")
    return path


def _push(
    monkeypatch: pytest.MonkeyPatch, sync: LabSync, *file_types: ConfigFileType, **config: Any
) -> GitHubPushResultsDict:
    monkeypatch.setattr(f"{GITHUB}.get_run_logger", MagicMock())
    monkeypatch.setattr(f"{GITHUB}.ConfigLoader.load_workflow", dict)
    monkeypatch.setattr(f"{GITHUB}.synced_config_capability", lambda _backend_name: sync)
    integration = GitHubIntegration("alice", "chip-1", "20240101-001", project_id="proj-1")
    return integration.push_files(
        GitHubPushConfig(enabled=True, file_types=list(file_types), branch="calib", **config)
    )


def test_the_backend_selects_files_and_core_pushes_them_where_they_live(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes
) -> None:
    note = _write(root / "chips" / "chip-1" / "notes" / "note.json")
    params = _write(root / "chips" / "chip-1" / "parameters" / "all.toml")
    sync = LabSync(root=root, files={"calib_note": (note,), "all_params": (params,)})

    results = _push(
        monkeypatch,
        sync,
        ConfigFileType.CALIB_NOTE,
        ConfigFileType.ALL_PARAMS,
        params_file_names=["all.toml"],
    )

    assert results == {
        "calib_note": "aaa111",
        "all_params": {"commit": "bbb222", "files": ["all.toml"]},
    }
    assert pushes.single.call_args.kwargs["source_path"] == str(note)
    assert pushes.single.call_args.kwargs["repo_subpath"] == "chips/chip-1/notes/note.json"
    assert pushes.batch.call_args.kwargs["files"] == [
        (str(params), "chips/chip-1/parameters/all.toml")
    ]
    common = {"chip_id": "chip-1", "project_id": "proj-1", "username": "alice"}
    assert sync.calls == [
        {**common, "file_type": "calib_note", "file_names": None},
        {**common, "file_type": "all_params", "file_names": ["all.toml"]},
    ]
    pushes.sync_local.assert_called_once()
    assert pushes.sync_local.call_args.args[2] == root


def test_a_backend_without_files_pushes_nothing(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes
) -> None:
    results = _push(
        monkeypatch, LabSync(root=root), ConfigFileType.CALIB_NOTE, ConfigFileType.ALL_PARAMS
    )

    assert results == {
        "calib_note": "No files to commit",
        "all_params": {"status": "No files to push"},
    }
    pushes.single.assert_not_called()
    pushes.batch.assert_not_called()
    pushes.sync_local.assert_not_called()


def test_several_note_files_are_pushed_in_one_commit(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes
) -> None:
    notes = (_write(root / "a.json"), _write(root / "b.json"))

    results = _push(
        monkeypatch, LabSync(root=root, files={"calib_note": notes}), ConfigFileType.CALIB_NOTE
    )

    assert results == {"calib_note": "bbb222"}
    assert [subpath for _, subpath in pushes.batch.call_args.kwargs["files"]] == [
        "a.json",
        "b.json",
    ]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (FileNotFoundError("Directory not found: /x"), {"error": "Directory not found: /x"}),
        (ValueError("Invalid params file name: 'a/b'"), "Error: Invalid params file name: 'a/b'"),
    ],
)
def test_a_selection_error_keeps_its_result_shape(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes, error: Exception, expected: object
) -> None:
    results = _push(monkeypatch, LabSync(root=root, error=error), ConfigFileType.ALL_PARAMS)

    assert results == {"all_params": expected}
    pushes.batch.assert_not_called()
    pushes.sync_local.assert_not_called()


def _escape(kind: str, root: Path) -> Path:
    """A path a backend must not be able to push from ``root``."""
    secret = _write(root.parent / "elsewhere" / "secret.yaml")
    link = root / "link"
    if kind == "outside":
        return secret
    if kind == "parent traversal":
        return root / ".." / "elsewhere" / "secret.yaml"
    if kind == "sibling prefix":
        return _write(root.parent / f"{root.name}-other" / "secret.yaml")
    if kind == "file symlink":
        link.symlink_to(secret)
        return link
    if kind == "directory symlink":
        link.symlink_to(secret.parent, target_is_directory=True)
        return link / secret.name
    git_config = _write(root / ".git" / "config")
    if kind == "symlink to the Git directory":
        link.symlink_to(git_config)
        return link
    return git_config


@pytest.mark.parametrize("file_type", list(ConfigFileType))
@pytest.mark.parametrize(
    "kind",
    [
        "outside",
        "parent traversal",
        "sibling prefix",
        "file symlink",
        "directory symlink",
        "Git directory",
        "symlink to the Git directory",
    ],
)
def test_a_file_outside_the_repository_files_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    pushes: Pushes,
    kind: str,
    file_type: ConfigFileType,
) -> None:
    files = (_write(root / "ok.yaml"), _escape(kind, root))

    results = _push(monkeypatch, LabSync(root=root, files={file_type.value: files}), file_type)

    message = results[file_type.value]
    assert isinstance(message, str)
    assert message.startswith("Error: ")
    assert "the configuration repository" in message
    # One refused file refuses the whole push, so no part of it lands.
    pushes.single.assert_not_called()
    pushes.batch.assert_not_called()
    pushes.sync_local.assert_not_called()


def test_a_checkout_reached_through_a_symlink_still_pushes(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes
) -> None:
    alias = root.parent / "alias"
    alias.symlink_to(root, target_is_directory=True)
    _write(root / "params" / "a.yaml")
    params = alias / "params" / "a.yaml"

    results = _push(
        monkeypatch,
        LabSync(root=alias, files={"all_params": (params,)}),
        ConfigFileType.ALL_PARAMS,
    )

    assert results == {"all_params": {"commit": "bbb222", "files": ["a.yaml"]}}
    assert pushes.batch.call_args.kwargs["files"] == [
        (str(root / "params" / "a.yaml"), "params/a.yaml")
    ]


def test_a_link_inside_the_checkout_pushes_the_file_it_names(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes
) -> None:
    params = _write(root / "chip-1" / "a.yaml")
    (root / "current").symlink_to(root / "chip-1", target_is_directory=True)
    linked = root / "current" / "a.yaml"

    _push(
        monkeypatch,
        LabSync(root=root, files={"all_params": (linked,)}),
        ConfigFileType.ALL_PARAMS,
    )

    assert pushes.batch.call_args.kwargs["files"] == [(str(params), "chip-1/a.yaml")]


def _alias(root: Path) -> tuple[Path, Path]:
    """``different.yaml`` and the link ``allowed.yaml`` to it."""
    different = _write(root / "params" / "different.yaml")
    allowed = root / "params" / "allowed.yaml"
    allowed.symlink_to(different)
    return allowed, different


@pytest.mark.parametrize("allowlist", [["allowed.yaml"], []])
def test_the_allowlist_holds_for_the_file_a_link_names(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes, allowlist: list[str]
) -> None:
    allowed, _ = _alias(root)

    results = _push(
        monkeypatch,
        LabSync(root=root, files={"all_params": (allowed,)}),
        ConfigFileType.ALL_PARAMS,
        params_file_names=allowlist,
    )

    message = results["all_params"]
    assert isinstance(message, str)
    assert message.startswith("Error: params/different.yaml is not one of the configured")
    pushes.batch.assert_not_called()
    pushes.sync_local.assert_not_called()


@pytest.mark.parametrize("allowlist", [None, ["allowed.yaml", "different.yaml"]])
def test_a_link_and_its_file_are_pushed_once_and_reported_by_destination(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes, allowlist: list[str] | None
) -> None:
    allowed, different = _alias(root)

    results = _push(
        monkeypatch,
        LabSync(root=root, files={"all_params": (allowed, different)}),
        ConfigFileType.ALL_PARAMS,
        params_file_names=allowlist,
    )

    assert results == {"all_params": {"commit": "bbb222", "files": ["different.yaml"]}}
    assert pushes.batch.call_args.kwargs["files"] == [(str(different), "params/different.yaml")]


def test_an_empty_allowlist_reaches_the_backend_and_pushes_nothing(
    monkeypatch: pytest.MonkeyPatch, root: Path, pushes: Pushes
) -> None:
    sync = LabSync(root=root)

    results = _push(monkeypatch, sync, ConfigFileType.ALL_PARAMS, params_file_names=[])

    assert results == {"all_params": {"status": "No files to push"}}
    assert sync.calls[0]["file_names"] == []
    pushes.batch.assert_not_called()
