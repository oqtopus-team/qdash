"""Tests for runtime path resolution helpers."""

import logging
import shutil
from pathlib import Path

import pytest

from qdash.common.config import path_resolver
from qdash.common.config.path_resolver import (
    PathOutsideCalibData,
    execution_calib_data_dir,
    is_core_calibtasks_package,
    resolve_calib_data_path,
    resolve_custom_calibtasks_path,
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


CORE_CALIBTASKS = Path(__file__).parents[4] / "src" / "qdash" / "workflow" / "calibtasks"


def _copy_core_calibtasks(root: Path) -> Path:
    """Copy the core package's modules to ``root/qdash/workflow/calibtasks``, as a mount would."""
    target = root / "qdash" / "workflow" / "calibtasks"
    target.mkdir(parents=True)
    for module in CORE_CALIBTASKS.glob("*.py"):
        shutil.copy(module, target / module.name)
    (target / "__pycache__").mkdir()
    return target


@pytest.fixture
def clean_task_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(path_resolver, "_warned_core_calibtasks", set())
    return monkeypatch


def test_the_repository_task_package_is_the_core_package() -> None:
    """The 1.11.0 .env.example value, ./src/qdash/workflow/calibtasks, names this directory."""
    assert is_core_calibtasks_package(CORE_CALIBTASKS)


def test_the_legacy_task_path_falls_back_to_the_plugin_catalog(
    tmp_path: Path, clean_task_env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The API container sees the core package at /app/source/qdash/workflow/calibtasks."""
    core = _copy_core_calibtasks(tmp_path / "app" / "source")
    clean_task_env.setenv("CALIB_TASKS_PATH", str(core))

    with caplog.at_level(logging.WARNING, logger=path_resolver.__name__):
        assert resolve_custom_calibtasks_path() is None
        assert resolve_custom_calibtasks_path() is None

    warnings = [r for r in caplog.records if "core qdash.workflow.calibtasks" in r.message]
    assert len(warnings) == 1
    assert "Remove CALIB_TASKS_PATH" in warnings[0].getMessage()


def test_the_repository_task_package_falls_back_too(clean_task_env: pytest.MonkeyPatch) -> None:
    clean_task_env.setenv("CALIB_TASKS_PATH", f"{CORE_CALIBTASKS}/")

    assert resolve_custom_calibtasks_path() is None


def test_a_legacy_calib_tasks_path_gives_way_to_caltasks_path(
    tmp_path: Path, clean_task_env: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "custom"
    custom.mkdir()
    clean_task_env.setenv("CALIB_TASKS_PATH", str(_copy_core_calibtasks(tmp_path)))
    clean_task_env.setenv("CALTASKS_PATH", str(custom))

    assert resolve_custom_calibtasks_path() == custom.resolve()


def test_a_core_package_copy_with_a_backend_directory_stays_custom(
    tmp_path: Path, clean_task_env: pytest.MonkeyPatch
) -> None:
    """An operator who kept tasks under the old path keeps them."""
    core = _copy_core_calibtasks(tmp_path)
    (core / "qubex").mkdir()
    clean_task_env.setenv("CALIB_TASKS_PATH", str(core))

    assert resolve_custom_calibtasks_path() == core.resolve()


@pytest.mark.parametrize(
    "layout",
    [
        # A custom directory mounted at the same container path, without the core modules.
        ("qdash/workflow/calibtasks/qubex/my_task.py",),
        ("qdash/workflow/calibtasks/README.md",),
        # The core modules under another directory name.
        (
            "lab_tasks/__init__.py",
            "lab_tasks/loader.py",
            "lab_tasks/extensions.py",
        ),
    ],
)
def test_custom_task_directories_are_kept(
    tmp_path: Path, clean_task_env: pytest.MonkeyPatch, layout: tuple[str, ...]
) -> None:
    for relative in layout:
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text("")
    root = tmp_path / Path(layout[0]).parts[0]
    configured = root if root.name == "lab_tasks" else tmp_path / "qdash/workflow/calibtasks"
    clean_task_env.setenv("CALIB_TASKS_PATH", str(configured))

    assert resolve_custom_calibtasks_path() == configured.resolve()
