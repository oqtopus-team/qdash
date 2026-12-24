"""The task catalog overlays CALIB_TASKS_EXTRA_PATHS on the built-in or custom base tasks."""

from __future__ import annotations

import logging
import os
import textwrap
from typing import TYPE_CHECKING

import pytest
from fastapi import HTTPException

from qdash.api.lib.task_catalog import load_bundled_task_catalog
from qdash.api.services.task_file_service import TaskFileService

if TYPE_CHECKING:
    from pathlib import Path


def write_task(path: Path, name: str, description: str = "Custom task.") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        textwrap.dedent(
            f'''
            class {name}:
                """{description}"""

                name: str = "{name}"
                task_type: str = "qubit"
            '''
        ),
        encoding="utf-8",
    )


def builtin_names(backend: str) -> list[str]:
    return [str(task["name"]) for task in load_bundled_task_catalog()["backends"][backend]]


@pytest.fixture(autouse=True)
def no_task_path_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH", "CALIB_TASKS_EXTRA_PATHS"):
        monkeypatch.delenv(name, raising=False)


def borrowed_fake_task() -> str:
    """A built-in emulator task the Qubex emulator backend borrows from qubex."""
    return next(name for name in builtin_names("qubex_emulator") if name in builtin_names("qubex"))


def test_extra_tasks_add_to_the_built_in_manifest(tmp_path: Path) -> None:
    write_task(tmp_path / "qubex" / "lab" / "sweep.py", "LabSweep")

    tasks = TaskFileService(extra_paths=[tmp_path]).list_task_info("qubex").tasks

    names = {task.name for task in tasks}
    assert names == {*builtin_names("qubex"), "LabSweep"}
    lab_sweep = next(task for task in tasks if task.name == "LabSweep")
    assert lab_sweep.file_path == "lab/sweep.py"
    assert lab_sweep.description == "Custom task."


def test_extra_task_replaces_the_built_in_task_of_the_same_name(tmp_path: Path) -> None:
    write_task(tmp_path / "qubex" / "rabi.py", "CheckRabi", "Lab Rabi.")

    service = TaskFileService(extra_paths=[tmp_path])
    tasks = [task for task in service.list_task_info("qubex").tasks if task.name == "CheckRabi"]

    assert [(task.file_path, task.description) for task in tasks] == [("rabi.py", "Lab Rabi.")]
    names = service.task_names("qubex")
    assert names.count("CheckRabi") == 1
    assert len(names) == len(builtin_names("qubex"))


def test_task_names_keep_built_in_order_and_append_new_tasks(tmp_path: Path) -> None:
    write_task(tmp_path / "qubex" / "a_new.py", "ZetaLabTask")
    write_task(tmp_path / "qubex" / "b_rabi.py", "CheckRabi")

    builtin_order = TaskFileService(extra_paths=[]).task_names("qubex")
    names = TaskFileService(extra_paths=[tmp_path]).task_names("qubex")

    assert names == [*builtin_order, "ZetaLabTask"]


def test_later_extra_path_wins(tmp_path: Path) -> None:
    write_task(tmp_path / "first" / "qubex" / "shared.py", "SharedLab", "First.")
    write_task(tmp_path / "second" / "qubex" / "shared.py", "SharedLab", "Second.")

    service = TaskFileService(extra_paths=[tmp_path / "first", tmp_path / "second"])
    shared = [task for task in service.list_task_info("qubex").tasks if task.name == "SharedLab"]

    assert [task.description for task in shared] == ["Second."]


def test_extra_backend_is_listed_and_served(tmp_path: Path) -> None:
    write_task(tmp_path / "labsim" / "probe.py", "LabSimProbe")
    (tmp_path / "_private").mkdir()
    (tmp_path / "not-a-backend").mkdir()
    (tmp_path / ".hidden").mkdir()

    service = TaskFileService(extra_paths=[tmp_path])

    backends = [backend.name for backend in service.list_backends().backends]
    assert backends == sorted({*load_bundled_task_catalog()["backends"], "demo_emulator", "labsim"})
    assert [task.name for task in service.list_task_info("labsim").tasks] == ["LabSimProbe"]
    assert service.task_names("labsim") == ["LabSimProbe"]


def test_backend_in_no_layer_is_not_found(tmp_path: Path) -> None:
    write_task(tmp_path / "qubex" / "sweep.py", "LabSweep")

    service = TaskFileService(extra_paths=[tmp_path])

    with pytest.raises(HTTPException) as excinfo:
        service.list_task_info("labsim")
    assert excinfo.value.status_code == 404


def test_extra_paths_come_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_task(tmp_path / "first" / "qubex" / "a.py", "EnvTaskA")
    write_task(tmp_path / "second" / "qubex" / "b.py", "EnvTaskB")
    monkeypatch.setenv(
        "CALIB_TASKS_EXTRA_PATHS",
        os.pathsep.join(
            [str(tmp_path / "first"), str(tmp_path / "missing"), str(tmp_path / "second")]
        ),
    )

    service = TaskFileService()

    assert service._base_path is None
    names = {task.name for task in service.list_task_info("qubex").tasks}
    assert {"EnvTaskA", "EnvTaskB"} <= names


def test_missing_extra_paths_keep_the_built_in_catalog(tmp_path: Path) -> None:
    service = TaskFileService(extra_paths=[tmp_path / "missing"])

    assert service.task_names("qubex") == TaskFileService(extra_paths=[]).task_names("qubex")


def test_emulator_backend_follows_a_custom_qubex_task_it_borrows(tmp_path: Path) -> None:
    borrowed = borrowed_fake_task()
    write_task(tmp_path / "qubex" / "override.py", borrowed, "Lab version.")
    write_task(
        tmp_path / "qubex" / "emulator_bring_up.py", "QubexEmulatorBringUp", "Not an emulator task."
    )

    fake = {
        task.name: task
        for task in TaskFileService(extra_paths=[tmp_path]).list_task_info("qubex_emulator").tasks
    }

    assert fake[borrowed].description == "Lab version."
    # QubexEmulatorBringUp is the Qubex emulator backend's own task, so a qubex task of that name does not replace it.
    assert fake["QubexEmulatorBringUp"].description != "Not an emulator task."


def test_custom_fake_task_wins_over_a_custom_qubex_task(tmp_path: Path) -> None:
    borrowed = borrowed_fake_task()
    write_task(tmp_path / "qubex" / "override.py", borrowed, "Qubex version.")
    write_task(tmp_path / "qubex_emulator" / "override.py", borrowed, "Fake version.")

    fake = {
        task.name: task
        for task in TaskFileService(extra_paths=[tmp_path]).list_task_info("qubex_emulator").tasks
    }

    assert fake[borrowed].description == "Fake version."


def test_extras_overlay_a_legacy_calib_tasks_path(tmp_path: Path) -> None:
    base = tmp_path / "calibtasks"
    write_task(base / "qubex" / "base_task.py", "BaseOnly")
    write_task(base / "qubex" / "shared.py", "Shared", "Base.")
    extra = tmp_path / "extra"
    write_task(extra / "qubex" / "shared.py", "Shared", "Extra.")
    write_task(extra / "labsim" / "probe.py", "LabSimProbe")

    service = TaskFileService(base, extra_paths=[extra])

    assert [backend.name for backend in service.list_backends().backends] == [
        "demo_emulator",
        "labsim",
        "qubex",
    ]
    assert service.task_names("qubex") == ["BaseOnly", "Shared"]
    shared = next(task for task in service.list_task_info("qubex").tasks if task.name == "Shared")
    assert shared.description == "Extra."
    assert service.task_names("labsim") == ["LabSimProbe"]


def test_legacy_calib_tasks_path_without_extras_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "calibtasks"
    write_task(base / "qubex" / "only.py", "BaseOnly")
    monkeypatch.setenv("CALIB_TASKS_PATH", str(base))

    service = TaskFileService()

    assert service._extra_paths == ()
    assert [backend.name for backend in service.list_backends().backends] == [
        "demo_emulator",
        "qubex",
    ]
    assert service.task_names("qubex") == ["BaseOnly"]
    with pytest.raises(HTTPException) as excinfo:
        service.list_task_info("qubex_emulator")
    assert excinfo.value.status_code == 404


def test_extra_backend_link_outside_its_directory_is_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    outside = tmp_path / "outside"
    write_task(outside / "secret.py", "OutsideTask")
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "qubex").symlink_to(outside, target_is_directory=True)

    with caplog.at_level(logging.WARNING):
        tasks = TaskFileService(extra_paths=[extra]).list_task_info("qubex").tasks

    assert "OutsideTask" not in {task.name for task in tasks}
    assert {task.name for task in tasks} == set(builtin_names("qubex"))
    assert "Skipping custom task backend" in caplog.text


def test_extra_sources_do_not_follow_links_out_of_the_backend(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    write_task(outside / "secret.py", "OutsideTask")
    extra = tmp_path / "extra"
    write_task(extra / "qubex" / "inside.py", "InsideTask")
    (extra / "qubex" / "linked").symlink_to(outside, target_is_directory=True)

    names = {
        task.name for task in TaskFileService(extra_paths=[extra]).list_task_info("qubex").tasks
    }

    assert "InsideTask" in names
    assert "OutsideTask" not in names


@pytest.mark.parametrize("backend", ["../extra", "..", "qubex/../qubex", ".hidden"])
def test_invalid_backend_names_are_rejected_with_extras(tmp_path: Path, backend: str) -> None:
    write_task(tmp_path / "qubex" / "inside.py", "InsideTask")
    service = TaskFileService(extra_paths=[tmp_path])

    with pytest.raises(HTTPException) as excinfo:
        service.list_task_info(backend)
    assert excinfo.value.status_code == 400
    with pytest.raises(HTTPException):
        service.task_names(backend)


def test_changed_extra_source_refreshes_the_cached_list(tmp_path: Path) -> None:
    source = tmp_path / "qubex" / "sweep.py"
    write_task(source, "LabSweep", "Before.")
    service = TaskFileService(extra_paths=[tmp_path])
    service.list_task_info("qubex")

    write_task(source, "LabSweep", "After.")
    os.utime(source, (source.stat().st_atime, source.stat().st_mtime + 10))

    tasks = service.list_task_info("qubex").tasks
    assert next(task for task in tasks if task.name == "LabSweep").description == "After."
