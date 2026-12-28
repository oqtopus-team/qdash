"""Tests for runtime path resolution helpers."""

import logging
import os
import shutil
from pathlib import Path

import pytest

from qdash.common.config import path_resolver
from qdash.common.config.path_resolver import (
    PathOutsideCalibData,
    execution_calib_data_dir,
    is_core_calibtasks_package,
    locate_calib_data_path,
    resolve_active_calib_data_path,
    resolve_calib_data_path,
    resolve_custom_calibtasks_path,
    resolve_served_calib_data_path,
    resolve_workflow_path,
    to_portable_calib_data_path,
)
from qdash.common.config.paths import resolve_figure_preview_cache_dir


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


FIGURE = "admin/20261226/001/fig/CheckRabi_Q00.png"


def _figure(base: Path, relative: str = FIGURE) -> Path:
    path = base / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"png")
    return path


@pytest.fixture
def docker_and_native(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """The calibration data directories of a container and a native instance."""
    docker, native = tmp_path / "app" / "calib_data", tmp_path / "home" / "data" / "calib"
    docker.mkdir(parents=True)
    native.mkdir(parents=True)
    monkeypatch.setattr(path_resolver, "CALIB_DATA_BASE", docker)
    return docker, native


@pytest.mark.parametrize("direction", ["docker-to-native", "native-to-docker"])
def test_a_portable_path_survives_a_move_between_docker_and_native(
    docker_and_native: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    docker, native = docker_and_native
    source, target = (docker, native) if direction == "docker-to-native" else (native, docker)

    monkeypatch.setenv("CALIB_DATA_PATH", str(source))
    written = _figure(source)
    stored = to_portable_calib_data_path(written)
    assert stored == FIGURE

    written.unlink()
    moved = _figure(target)
    monkeypatch.setenv("CALIB_DATA_PATH", str(target))

    assert resolve_calib_data_path(stored) == moved
    assert resolve_served_calib_data_path(stored) == moved.resolve()


def test_a_container_path_is_portable_on_a_native_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))

    assert to_portable_calib_data_path(f"/app/calib_data/{FIGURE}") == FIGURE


def test_a_portable_path_through_a_symlinked_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writer may hold either name of a symlinked root."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setenv("CALIB_DATA_PATH", str(link))

    assert to_portable_calib_data_path(link / FIGURE) == FIGURE
    assert to_portable_calib_data_path(real / FIGURE) == FIGURE


@pytest.mark.parametrize(
    ("path", "expected"),
    [("", ""), (FIGURE, FIGURE), ("./admin//fig/a.png", "admin/fig/a.png")],
)
def test_a_relative_path_is_only_normalized(path: str, expected: str) -> None:
    assert to_portable_calib_data_path(path) == expected


def test_a_path_outside_the_root_has_no_portable_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "calib_data"
    monkeypatch.setenv("CALIB_DATA_PATH", str(base))

    for outside in (f"{tmp_path}/other/a.png", f"{base}/../secret.txt", f"{base}_old/a.png"):
        assert to_portable_calib_data_path(outside) == outside
    assert to_portable_calib_data_path(f"{base}/admin/../bob/a.png") == "bob/a.png"


@pytest.mark.parametrize("path", ["../secret", "admin/../../secret", "admin/../secret"])
def test_a_relative_path_with_parent_segments_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    base = tmp_path / "calib_data"
    base.mkdir()
    (tmp_path / "secret").write_text("x")
    (base / "secret").write_text("x")
    monkeypatch.setenv("CALIB_DATA_PATH", str(base))
    monkeypatch.chdir(base)

    for resolve in (
        to_portable_calib_data_path,
        resolve_calib_data_path,
        resolve_served_calib_data_path,
    ):
        with pytest.raises(PathOutsideCalibData):
            resolve(path)


@pytest.mark.parametrize("path", ["link.txt", "linked/secret.txt", "/etc/passwd"])
def test_served_paths_never_leave_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    base, outside = tmp_path / "calib_data", tmp_path / "outside"
    base.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("x")
    (base / "link.txt").symlink_to(outside / "secret.txt")
    (base / "linked").symlink_to(outside)
    monkeypatch.setenv("CALIB_DATA_PATH", str(base))

    with pytest.raises(PathOutsideCalibData):
        resolve_served_calib_data_path(path)


@pytest.mark.parametrize(
    "path", ["bad\x00.png", "..\\a.png", "admin\\a.png", "/app/calib_data/b\x00"]
)
def test_a_path_that_cannot_name_a_calibration_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))

    for resolve in (
        to_portable_calib_data_path,
        resolve_calib_data_path,
        resolve_served_calib_data_path,
    ):
        with pytest.raises(PathOutsideCalibData):
            resolve(path)


def test_a_name_too_long_for_the_filesystem_never_raises_an_os_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python 3.13 and earlier disagree on whether the lookup raises; the caller's must not."""
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))

    for path in ("a" * 512 + ".png", f"{tmp_path}/{'a' * 512}.png"):
        try:
            found = resolve_served_calib_data_path(path).is_file()
        except PathOutsideCalibData:
            found = False
        assert not found


@pytest.mark.parametrize(
    "error", [OSError("name too long"), ValueError("bad"), RuntimeError("loop")]
)
@pytest.mark.parametrize("path", ["a.png", "{base}/a.png", "/app/calib_data/a.png"])
def test_a_failed_lookup_is_reported_as_a_refused_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, path: str
) -> None:
    """Which lookups raise differs between Python versions; callers handle one error."""
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))

    def fail(_self: Path) -> bool:
        raise error

    monkeypatch.setattr(Path, "exists", fail)

    with pytest.raises(PathOutsideCalibData):
        resolve_served_calib_data_path(path.format(base=tmp_path))


def test_a_relative_path_never_falls_back_to_another_root(
    docker_and_native: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    docker, native = docker_and_native
    monkeypatch.setenv("CALIB_DATA_PATH", str(native))
    other = _figure(docker)

    assert resolve_calib_data_path(FIGURE) == native / FIGURE
    assert resolve_served_calib_data_path(FIGURE) == native.resolve() / FIGURE
    # The older absolute form still names the container's file, and maps once it is gone.
    assert resolve_calib_data_path(docker / FIGURE) == other
    moved = _figure(native)
    other.unlink()
    assert resolve_calib_data_path(docker / FIGURE) == moved


def test_a_relative_path_never_crosses_a_symlink_to_another_root(
    docker_and_native: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    docker, native = docker_and_native
    monkeypatch.setenv("CALIB_DATA_PATH", str(native))
    other = _figure(docker)
    (native / "linked").symlink_to(docker)
    (native / "inside").symlink_to(_figure(native).parent)

    for resolve in (resolve_served_calib_data_path, resolve_active_calib_data_path):
        with pytest.raises(PathOutsideCalibData):
            resolve(f"linked/{FIGURE}")
        assert resolve("inside/CheckRabi_Q00.png") == (native / FIGURE).resolve()
    # Older absolute records stay readable, but are never written or deleted there.
    assert resolve_served_calib_data_path(other) == other.resolve()
    with pytest.raises(PathOutsideCalibData):
        resolve_active_calib_data_path(other)


def test_an_existing_file_under_another_root_is_stored_absolute(
    docker_and_native: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative path would name a file under the active root instead."""
    docker, native = docker_and_native
    monkeypatch.setenv("CALIB_DATA_PATH", str(native))
    other = _figure(docker)

    stored = to_portable_calib_data_path(other)

    assert stored == str(other)
    assert resolve_served_calib_data_path(stored) == other.resolve()


def test_locating_a_stored_path_under_a_given_root(tmp_path: Path) -> None:
    for stored in (FIGURE, f"/app/calib_data/{FIGURE}", f"calib_data/{FIGURE}"):
        assert locate_calib_data_path(stored, tmp_path) == tmp_path / FIGURE
    assert locate_calib_data_path("/srv/other/a.png", tmp_path) == Path("/srv/other/a.png")
    # A directory of that name under the root wins over the older form.
    nested = _figure(tmp_path / "calib_data")
    assert locate_calib_data_path(f"calib_data/{FIGURE}", tmp_path) == nested


def test_a_relative_path_does_not_read_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "calib_data"
    base.mkdir()
    (tmp_path / "secret.txt").write_text("x")
    monkeypatch.setenv("CALIB_DATA_PATH", str(base))
    monkeypatch.chdir(tmp_path)

    assert resolve_calib_data_path("secret.txt") == base / "secret.txt"


def test_a_path_stored_relative_to_the_working_directory_still_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project-scoped migration stored these when CALIB_DATA_PATH was relative."""
    monkeypatch.setenv("CALIB_DATA_PATH", "./calib_data")
    monkeypatch.chdir(tmp_path)
    figure = _figure(tmp_path / "calib_data")

    assert resolve_served_calib_data_path(f"calib_data/{FIGURE}") == figure.resolve()


CORE_CALIBTASKS = Path(__file__).parents[4] / "src" / "qdash" / "workflow" / "calibtasks"


@pytest.mark.parametrize("name", ["0123.zip", "0123.meta.json"])
def test_staged_import_archives_are_never_served(
    docker_and_native: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    docker, native = docker_and_native
    monkeypatch.setenv("CALIB_DATA_PATH", str(native))
    relative = f"projects/p1/import-staging/{name}"
    link = native / "link"
    link.symlink_to(_figure(native, relative))
    directory_link = native / "linked"
    directory_link.symlink_to(native / "projects" / "p1")

    for path in (
        relative,
        native / relative,
        _figure(docker, relative),
        link,
        "link",
        f"linked/import-staging/{name}",
        f"Projects/p1/IMPORT-STAGING/{name}",
        "projects/p1/import-staging",
    ):
        with pytest.raises(PathOutsideCalibData):
            resolve_served_calib_data_path(path)


@pytest.mark.parametrize(
    "relative",
    [FIGURE, "projects/p1/knowledge/import-staging/a.zip", "admin/import-staging/a.zip"],
)
def test_files_outside_the_staging_directory_are_still_served(
    docker_and_native: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, relative: str
) -> None:
    _, native = docker_and_native
    monkeypatch.setenv("CALIB_DATA_PATH", str(native))
    stored = _figure(native, relative)

    assert resolve_served_calib_data_path(relative) == stored.resolve()
    assert resolve_served_calib_data_path(stored) == stored.resolve()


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


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("", "calib/.figure-preview-cache"),
        ("cache", "calib/cache"),
        ("{tmp}/ssd", "ssd"),
        ("off", None),
        (" None ", None),
        ("0", None),
    ],
)
def test_the_figure_preview_cache_dir(
    tmp_path: Path, configured: str, expected: str | None
) -> None:
    environ = {
        "CALIB_DATA_PATH": str(tmp_path / "calib"),
        "QDASH_FIGURE_PREVIEW_CACHE_DIR": configured.format(tmp=tmp_path),
    }

    assert resolve_figure_preview_cache_dir(environ) == (
        None if expected is None else tmp_path.resolve() / expected
    )


@pytest.mark.parametrize("configured", ["", "off", "projects", "."])
def test_the_figure_preview_cache_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    """The default directory is always refused, a configured one without hiding other files."""
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", configured)
    name = f"{'a' * 64}.webp"
    refused = [f".figure-preview-cache/aa/{name}"]
    if configured not in {"", "off"}:
        refused.append(f"{configured}/aa/{name}")
    for path in (FIGURE, *refused):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(b"x")

    assert resolve_served_calib_data_path(FIGURE) == tmp_path.resolve() / FIGURE
    for path in refused:
        for form in (path, tmp_path / path):
            with pytest.raises(PathOutsideCalibData):
                resolve_served_calib_data_path(form)


@pytest.fixture
def custom_cache_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An entry of a preview cache configured inside the calibration data tree."""
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", "previews")
    file = tmp_path / "previews" / "aa" / f"{'a' * 64}.webp"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"x")
    return file


@pytest.mark.parametrize("directory", ["PREVIEWS/aa", "Previews/AA"])
def test_another_letter_case_does_not_serve_the_figure_preview_cache(
    tmp_path: Path, custom_cache_file: Path, directory: str
) -> None:
    path = f"{directory}/{custom_cache_file.name}"
    if not (tmp_path / path).exists():
        pytest.skip("the filesystem is case-sensitive")

    for form in (path, tmp_path / path):
        with pytest.raises(PathOutsideCalibData):
            resolve_served_calib_data_path(form)


def test_a_cache_directory_that_does_not_exist_is_compared_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", "previews")
    monkeypatch.setattr(os.path, "normcase", lambda path: os.fspath(path).lower())

    with pytest.raises(PathOutsideCalibData):
        resolve_served_calib_data_path(f"PREVIEWS/aa/{'a' * 64}.webp")


def test_a_link_does_not_serve_the_figure_preview_cache(
    tmp_path: Path, custom_cache_file: Path
) -> None:
    """Neither a link to the cache or a shard, nor a shard that links to another directory."""
    cache_dir, name = custom_cache_file.parent.parent, custom_cache_file.name
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / name).write_bytes(b"x")
    links = {
        tmp_path / "cache-link": cache_dir,
        tmp_path / "shard-link": custom_cache_file.parent,
        cache_dir / "bb": outside,
    }
    for link, target in links.items():
        link.symlink_to(target, target_is_directory=True)
    (tmp_path / "file-link.webp").symlink_to(custom_cache_file)

    for path in (
        f"cache-link/aa/{name}",
        f"shard-link/{name}",
        f"previews/bb/{name}",
        "file-link.webp",
    ):
        for form in (path, tmp_path / path):
            with pytest.raises(PathOutsideCalibData):
                resolve_served_calib_data_path(form)


@pytest.mark.parametrize("configured", ["off", "new-cache"])
@pytest.mark.parametrize(
    "name",
    [
        f"{'a' * 64}.qdash-figprev.webp",
        f"{'a' * 64}.qdash-figprev.png",
        f".qdash-figprev-tmp.{'a' * 64}.1.1.{'b' * 16}",
    ],
)
def test_files_of_a_cache_configured_earlier_are_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str, name: str
) -> None:
    """The name alone identifies them, under any letter case and through a link."""
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", configured)
    file = tmp_path / "previews" / "aa" / name
    file.parent.mkdir(parents=True)
    file.write_bytes(b"x")
    (tmp_path / "alias").symlink_to(tmp_path / "previews", target_is_directory=True)
    (tmp_path / "alias.webp").symlink_to(file)

    for path in (
        f"previews/aa/{name}",
        f"PREVIEWS/AA/{name.upper()}",
        f"alias/aa/{name}",
        "alias.webp",
    ):
        for form in (path, tmp_path / path):
            with pytest.raises(PathOutsideCalibData):
                resolve_served_calib_data_path(form)


@pytest.mark.parametrize(
    "name",
    [f"{'a' * 64}.webp", f"{'a' * 64}.png", "CheckRabi_Q00.qdash-figprev.png", "f.svg", "f.json"],
)
def test_ordinary_files_in_a_shared_directory_are_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", "projects")
    file = tmp_path / "projects" / "fig" / name
    file.parent.mkdir(parents=True)
    file.write_bytes(b"x")

    assert resolve_served_calib_data_path(f"projects/fig/{name}") == file.resolve()
