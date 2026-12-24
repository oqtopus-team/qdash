"""GitHub pushes place each file at its backend layout path inside the configuration repository."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from qdash.workflow.service.github import GitHubIntegration, GitHubPushConfig
from qdash_qubex.config.paths import QubexPaths

if TYPE_CHECKING:
    from pathlib import Path


class NestedLayout:
    """A backend layout that keeps chips under ``chips/`` with differently named directories."""

    def __init__(self, config_base: Path) -> None:
        self._config_base = config_base

    @property
    def config_base(self) -> Path:
        return self._config_base

    def calib_note_json(self, chip_id: str) -> Path:
        return self._config_base / "chips" / chip_id / "notes" / "note.json"

    def props_yaml(self, chip_id: str) -> Path:
        return self.params_dir(chip_id) / "props.yaml"

    def params_yaml(self, chip_id: str) -> Path:
        return self.params_dir(chip_id) / "params.yaml"

    def params_dir(self, chip_id: str) -> Path:
        return self._config_base / "chips" / chip_id / "parameters"


def _integration(monkeypatch: pytest.MonkeyPatch, layout: Any) -> GitHubIntegration:
    monkeypatch.setattr("qdash.workflow.service.github.get_run_logger", MagicMock())
    monkeypatch.setattr("qdash.workflow.service.github.ConfigLoader.load_workflow", dict)
    monkeypatch.setattr(GitHubIntegration, "_layout_or_none", lambda self: layout)
    return GitHubIntegration("alice", "chip-1", "20240101-001")


def test_qubex_layout_keeps_its_historical_repository_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    layout = QubexPaths(tmp_path)
    integration = _integration(monkeypatch, layout)

    assert integration._repo_subpath(layout.calib_note_json("chip-1")) == (
        "chip-1/calibration/calib_note.json"
    )
    assert integration._repo_subpath(layout.params_yaml("chip-1")) == "chip-1/params/params.yaml"
    assert integration._repo_subpath(layout.params_dir("chip-1") / "props.yaml") == (
        "chip-1/params/props.yaml"
    )


def test_custom_layout_paths_are_pushed_where_the_layout_keeps_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    layout = NestedLayout(tmp_path)
    params_dir = layout.params_dir("chip-1")
    params_dir.mkdir(parents=True)
    (params_dir / "params.yaml").write_text("{}\n")
    batch = MagicMock(return_value="abc123")
    monkeypatch.setattr("qdash.workflow.service._internal.github_tasks.push_github_batch", batch)
    integration = _integration(monkeypatch, layout)

    integration._push_all_params(GitHubPushConfig(enabled=True))

    assert batch.call_args.kwargs["files"] == [
        (str(params_dir / "params.yaml"), "chips/chip-1/parameters/params.yaml")
    ]
    assert integration._repo_subpath(layout.calib_note_json("chip-1")) == (
        "chips/chip-1/notes/note.json"
    )


def test_a_layout_path_outside_the_repository_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    integration = _integration(monkeypatch, NestedLayout(tmp_path / "repo"))

    with pytest.raises(ValueError, match="outside the configuration repository"):
        integration._repo_subpath(tmp_path / "elsewhere" / "params.yaml")
