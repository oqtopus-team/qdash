"""Tests for runtime path resolution helpers."""

from pathlib import Path

import pytest

from qdash.common.config.path_resolver import (
    PathOutsideCalibData,
    execution_calib_data_dir,
    resolve_calib_data_path,
    resolve_served_calib_data_path,
    resolve_workflow_path,
)


def test_execution_calib_data_dir_returns_expected_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Build the execution directory under CALIB_DATA_PATH from username, date, and index."""
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))

    resolved = execution_calib_data_dir("tester", "20250101-001")

    assert resolved == tmp_path.resolve() / "tester" / "20250101" / "001"


def test_execution_calib_data_dir_defaults_to_the_container_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without CALIB_DATA_PATH the directory sits under the container's /app/calib_data."""
    monkeypatch.delenv("CALIB_DATA_PATH", raising=False)

    resolved = execution_calib_data_dir("tester", "20250101-001")

    assert resolved == Path("/app/calib_data/tester/20250101/001")


def test_execution_calib_data_dir_raises_for_missing_separator() -> None:
    """Reject execution ids that lack the required 'YYYYMMDD-NNN' separator."""
    with pytest.raises(ValueError, match="YYYYMMDD-NNN"):
        execution_calib_data_dir("tester", "20250101")


def test_resolve_calib_data_path_returns_existing_path(tmp_path: Path) -> None:
    """A path that already exists is returned unchanged."""
    figure = tmp_path / "figure.png"
    figure.write_bytes(b"png")

    assert resolve_calib_data_path(figure) == figure


def test_resolve_calib_data_path_maps_container_calib_data_path(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A container calib_data path is remapped onto the host CALIB_DATA_PATH."""
    local_base = tmp_path / "calib_data"
    figure = local_base / "proj-1" / "figure.png"
    figure.parent.mkdir(parents=True)
    figure.write_bytes(b"png")
    monkeypatch.setenv("CALIB_DATA_PATH", str(local_base))

    resolved = resolve_calib_data_path("/app/calib_data/proj-1/figure.png")

    assert resolved == figure


def test_resolve_calib_data_path_leaves_unmapped_missing_path(monkeypatch) -> None:
    """A missing path outside the container calib_data tree is returned unchanged."""
    monkeypatch.delenv("CALIB_DATA_PATH", raising=False)

    resolved = resolve_calib_data_path("/tmp/missing/figure.png")

    assert resolved == Path("/tmp/missing/figure.png")


def test_resolve_workflow_path_uses_container_path_when_available(tmp_path: Path) -> None:
    """resolve_workflow_path returns the container path when it exists."""
    container_path = tmp_path / "templates"
    container_path.mkdir()

    assert resolve_workflow_path(container_path, "templates") == container_path


def test_resolve_workflow_path_falls_back_to_repo_local_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_workflow_path falls back to the repo-local templates directory."""
    repo_root = Path(__file__).resolve().parents[4]
    monkeypatch.chdir(repo_root)

    resolved = resolve_workflow_path(Path("/missing/templates"), "templates")

    assert resolved == repo_root / "src/qdash/workflow/templates"


def test_a_padded_calib_data_path_serves_what_the_writer_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writers and the served-path check normalize CALIB_DATA_PATH the same way."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CALIB_DATA_PATH", " ./calib_data ")
    written = execution_calib_data_dir("tester", "20250101-001") / "a.png"
    written.parent.mkdir(parents=True)
    written.write_bytes(b"png")

    assert written == (tmp_path / "calib_data/tester/20250101/001/a.png").resolve()
    assert resolve_served_calib_data_path(written) == written
    assert resolve_calib_data_path("/app/calib_data/tester/20250101/001/a.png") == written


def test_a_padded_calib_data_path_still_refuses_paths_outside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CALIB_DATA_PATH", " ./calib_data ")
    outside = tmp_path / "secret.txt"
    outside.write_text("x")

    with pytest.raises(PathOutsideCalibData):
        resolve_served_calib_data_path(outside)
