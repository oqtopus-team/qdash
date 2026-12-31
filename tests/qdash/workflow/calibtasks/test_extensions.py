"""Custom calibration tasks load from CALIB_TASKS_EXTRA_PATHS next to the built-in tasks."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.plugins import get_tasks
from qdash.workflow.calibtasks import backend_tasks, extensions, loader
from qdash.workflow.calibtasks.extensions import (
    EXTENSION_PACKAGE_PREFIX,
    extension_package_name,
    import_custom_modules,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from qdash.plugin_sdk import BaseTask

    Load = Callable[..., Mapping[str, type[BaseTask]]]

REPO_ROOT = Path(__file__).resolve().parents[4]


def task_source(
    class_name: str, task_name: str, *, base: str = "QubexTask", description: str = "Task."
) -> str:
    package = "qdash_qubex.tasks" if base == "QubexTask" else "qdash_qubex_emulator.tasks"
    return textwrap.dedent(
        f"""
        from {package}.base import {base}


        class {class_name}({base}):
            \"\"\"{description}\"\"\"

            name = "{task_name}"
            task_type = "qubit"
        """
    )


def catalog_tasks(root: Path, backend: str = "qubex") -> dict[str, str | None]:
    """Return the API catalog's extension tasks of ``backend`` with their descriptions."""
    service = TaskFileService(calibtasks_base_path=root / "no-base", extra_paths=[root])
    return {task.name: task.description for task in service.list_task_info(backend).tasks}


def write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


@pytest.fixture(autouse=True)
def load(monkeypatch: pytest.MonkeyPatch) -> Iterator[Load]:
    """Return a loader of one backend's tasks with the given custom task directories.

    Each call loads the backend again, as a new worker process does, except that imported
    modules stay cached.
    """
    monkeypatch.setattr(extensions, "_failed_modules", set())
    monkeypatch.delenv("CALIB_TASKS_EXTRA_PATHS", raising=False)

    def load_backend(backend: str, *roots: Path) -> Mapping[str, type[BaseTask]]:
        monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", os.pathsep.join(map(str, roots)))
        monkeypatch.setattr(loader, "_published", {})
        # Publishing any backend derives the tasks of every loaded one from ``_definitions`` again,
        # so a custom task left there would reach the tests that run later in this process.
        monkeypatch.setattr(loader, "_definitions", {})
        return backend_tasks(backend)

    yield load_backend
    for name in [name for name in sys.modules if name.startswith(EXTENSION_PACKAGE_PREFIX)]:
        del sys.modules[name]


def module_stems(backend: str) -> list[str]:
    """Return the last name component of each custom module of ``backend``, in load order."""
    return [module.path.stem for module in import_custom_modules(backend)[0]]


def test_loads_tasks_from_each_root_under_their_backend(load: Load, tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    write(first / "qubex" / "lab" / "sweep.py", task_source("LabSweep", "LabSweep"))
    write(
        second / "qubex_emulator" / "probe.py",
        task_source("LabProbe", "LabProbe", base="QubexEmulatorTask"),
    )

    qubex = load("qubex", first, second)
    emulator = backend_tasks("qubex_emulator")

    package = extension_package_name(first.resolve())
    assert qubex["LabSweep"].__module__ == f"{package}.qubex.lab.sweep"
    assert "LabProbe" not in qubex
    package = extension_package_name(second.resolve())
    assert emulator["LabProbe"].__module__ == f"{package}.qubex_emulator.probe"


def test_missing_and_empty_roots_load_nothing(
    load: Load, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    expected = dict(load("qubex"))

    with caplog.at_level(logging.INFO, logger=extensions.__name__):
        tasks = load("qubex", tmp_path / "missing", empty)

    assert tasks == expected
    assert "does not exist" in caplog.text


def test_only_the_directory_of_the_loaded_backend_is_imported(load: Load, tmp_path: Path) -> None:
    write(tmp_path / "qubex" / "scoped.py", task_source("ScopedQubex", "ScopedQubex"))
    write(tmp_path / "other_lab" / "scoped.py", "raise RuntimeError('other backend')\n")

    assert "ScopedQubex" in load("qubex", tmp_path)

    imported = [name for name in sys.modules if name.startswith(EXTENSION_PACKAGE_PREFIX)]
    assert not [name for name in imported if "other_lab" in name]


def test_loading_twice_keeps_the_imported_classes(load: Load, tmp_path: Path) -> None:
    write(tmp_path / "qubex" / "once.py", task_source("OnceTask", "OnceTask"))

    first = load("qubex", tmp_path)["OnceTask"]

    assert backend_tasks("qubex")["OnceTask"] is first
    assert load("qubex", tmp_path)["OnceTask"] is first


def test_custom_task_replaces_plugin_task_and_the_borrower_follows(
    load: Load, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    plugin_tasks = load("qubex")
    borrowed = next(name for name in get_tasks("qubex_emulator") if name in plugin_tasks)
    replaced = plugin_tasks[borrowed]
    write(tmp_path / "qubex" / "override.py", task_source("Override", borrowed))

    with caplog.at_level(logging.INFO, logger=loader.__name__):
        emulator = load("qubex_emulator", tmp_path)

    custom = backend_tasks("qubex")[borrowed]
    assert custom.__name__ == "Override"
    assert f"replaces {replaced.__module__}.{replaced.__qualname__}" in caplog.text
    assert emulator[borrowed] is custom
    assert emulator["QubexEmulatorBringUp"].backend == "qubex_emulator"


def test_custom_task_may_extend_the_task_it_replaces(load: Load, tmp_path: Path) -> None:
    write(
        tmp_path / "qubex" / "check_t1.py",
        textwrap.dedent(
            """
            from qdash_qubex.tasks import CheckT1


            class LabCheckT1(CheckT1):
                name = "CheckT1"
                r2_threshold = 0.9
            """
        ),
    )
    # A later file that only imports the original does not bring it back.
    write(tmp_path / "qubex" / "z_uses_t1.py", "from qdash_qubex.tasks import CheckT1  # noqa\n")

    assert load("qubex", tmp_path)["CheckT1"].__name__ == "LabCheckT1"


def test_later_root_replaces_earlier_root(load: Load, tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    write(first / "qubex" / "tasks.py", task_source("FirstVersion", "SharedTask"))
    write(second / "qubex" / "tasks.py", task_source("SecondVersion", "SharedTask"))

    assert load("qubex", first, second)["SharedTask"].__name__ == "SecondVersion"
    assert load("qubex", second, first)["SharedTask"].__name__ == "FirstVersion"


def test_modules_can_import_siblings_and_private_helpers(load: Load, tmp_path: Path) -> None:
    backend = tmp_path / "qubex"
    write(
        backend / "_helpers.py",
        "DEFAULT_NAME = 'HelperNamedTask'\n" + task_source("SharedProbe", "SharedProbe"),
    )
    write(
        backend / "uses_helper.py",
        textwrap.dedent(
            """
            from qdash_qubex.tasks.base import QubexTask

            from ._helpers import DEFAULT_NAME, SharedProbe  # noqa: F401


            class HelperNamedTask(QubexTask):
                name = DEFAULT_NAME
                task_type = "qubit"
            """
        ),
    )

    tasks = load("qubex", tmp_path)

    assert {"HelperNamedTask", "SharedProbe"} <= set(tasks)
    # The helper is imported by the task module, never loaded as a task module itself.
    assert module_stems("qubex") == ["uses_helper"]


def test_skips_hidden_private_and_unimportable_entries(
    load: Load, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(tmp_path / "qubex" / ".hidden.py", "raise RuntimeError('hidden')\n")
    write(tmp_path / "qubex" / "__pycache__" / "x.py", "raise RuntimeError('cache')\n")
    write(tmp_path / "qubex" / "_private" / "x.py", "raise RuntimeError('private')\n")
    write(tmp_path / "qubex" / "not-a-module.py", "raise RuntimeError('dash')\n")
    write(tmp_path / "README.py", "raise RuntimeError('root file')\n")

    with caplog.at_level(logging.WARNING, logger=extensions.__name__):
        load("qubex", tmp_path)

    assert module_stems("qubex") == []
    assert "not-a-module.py" in caplog.text
    assert "Failed to load" not in caplog.text


def test_failing_module_is_left_out_and_not_retried(
    load: Load, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(
        tmp_path / "qubex" / "a_broken.py",
        task_source("HalfDefined", "HalfDefined") + "\nraise RuntimeError('boom')\n",
    )
    write(tmp_path / "qubex" / "b_working.py", task_source("StillLoaded", "StillLoaded"))

    with caplog.at_level(logging.ERROR, logger=extensions.__name__):
        first = load("qubex", tmp_path)
        second = load("qubex", tmp_path)

    for tasks in (first, second):
        assert "HalfDefined" not in tasks
        assert "StillLoaded" in tasks
    assert [record.getMessage() for record in caplog.records] == [
        f"Failed to load custom calibration task module {tmp_path / 'qubex' / 'a_broken.py'}"
    ]


def test_ambiguous_module_is_left_out(
    load: Load, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(
        tmp_path / "qubex" / "a_twice.py",
        task_source("FirstTwin", "Twin") + task_source("SecondTwin", "Twin"),
    )
    write(tmp_path / "qubex" / "b_working.py", task_source("StillLoaded", "StillLoaded"))

    with caplog.at_level(logging.ERROR, logger=loader.__name__):
        tasks = load("qubex", tmp_path)

    assert "Twin" not in tasks
    assert "StillLoaded" in tasks
    assert "a_twice.py" in caplog.text
    assert "defines task 'Twin' of backend 'qubex' more than once" in caplog.text


@pytest.mark.parametrize(
    "malformed",
    [
        task_source("Bad", "Bad").replace('"Bad"', '["InvalidName"]'),
        task_source("Bad", "Bad") + "\nBad.name = ['InvalidName']\n",
        task_source("Bad", "Bad") + "\nBad.backend = ['qubex']\n",
    ],
    ids=["declared-name", "changed-name", "changed-backend"],
)
def test_malformed_declaration_is_left_out(
    load: Load, tmp_path: Path, caplog: pytest.LogCaptureFixture, malformed: str
) -> None:
    write(tmp_path / "qubex" / "a_malformed.py", malformed)
    write(tmp_path / "qubex" / "b_working.py", task_source("StillLoaded", "StillLoaded"))

    tasks = load("qubex", tmp_path)

    assert "StillLoaded" in tasks
    assert "CheckT1" in tasks
    assert all(isinstance(name, str) for name in tasks)
    assert "a_malformed.py" in caplog.text
    assert "Bad must define" in caplog.text


def test_failed_module_does_not_lose_a_sibling_it_imported(load: Load, tmp_path: Path) -> None:
    backend = tmp_path / "qubex"
    write(backend / "z_good.py", task_source("GoodSibling", "GoodSibling"))
    write(
        backend / "a_broken.py",
        task_source("PartialTask", "PartialTask")
        + "\nfrom . import z_good  # noqa: E402\n\nraise RuntimeError('boom')\n",
    )

    tasks = load("qubex", tmp_path)

    assert "PartialTask" not in tasks
    good = tasks["GoodSibling"]
    assert good.__module__ == f"{extension_package_name(tmp_path.resolve())}.qubex.z_good"
    assert module_stems("qubex") == ["z_good"]
    assert load("qubex", tmp_path)["GoodSibling"] is good


def test_sibling_holding_a_task_of_a_failed_module_does_not_publish_it(
    load: Load, tmp_path: Path
) -> None:
    backend = tmp_path / "qubex"
    write(
        backend / "a_broken.py",
        task_source("PartialTask", "PartialTask")
        + "\nfrom . import b_holds  # noqa: E402, F401\n\nraise RuntimeError('boom')\n",
    )
    write(backend / "b_holds.py", "from .a_broken import PartialTask  # noqa: F401\n")

    assert "PartialTask" not in load("qubex", tmp_path)


def test_failed_module_cannot_publish_through_a_sibling(load: Load, tmp_path: Path) -> None:
    backend = tmp_path / "qubex"
    write(backend / "a_good.py", "TASKS = []\n" + task_source("Healthy", "Contested"))
    write(
        backend / "b_broken.py",
        "from .a_good import TASKS\n"
        + task_source("FailedOnly", "Contested")
        + "\nTASKS.append(FailedOnly)\nraise RuntimeError('boom')\n",
    )

    assert load("qubex", tmp_path)["Contested"].__name__ == "Healthy"


def test_worker_and_catalog_keep_the_same_duplicate_declaration(load: Load, tmp_path: Path) -> None:
    backend = tmp_path / "qubex"
    write(backend / "a_first.py", task_source("FirstDup", "DupTask", description="First."))
    write(backend / "nested" / "b.py", task_source("NestedDup", "DupTask", description="Nested."))
    write(backend / "z_last.py", task_source("LastDup", "DupTask", description="Last."))

    # Relative path order: a_first.py, nested/b.py, z_last.py; the last one wins in both.
    assert load("qubex", tmp_path)["DupTask"].__name__ == "LastDup"
    assert catalog_tasks(tmp_path)["DupTask"] == "Last."


def test_module_imported_by_an_earlier_sibling_still_wins_in_path_order(
    load: Load, tmp_path: Path
) -> None:
    backend = tmp_path / "qubex"
    write(backend / "z_last.py", task_source("LastDup", "DupTask", description="Last."))
    write(
        backend / "a_first.py",
        "from . import z_last  # noqa: F401\n"
        + task_source("FirstDup", "DupTask", description="First."),
    )

    assert load("qubex", tmp_path)["DupTask"].__name__ == "LastDup"
    assert catalog_tasks(tmp_path)["DupTask"] == "Last."
    assert module_stems("qubex") == ["a_first", "z_last"]


def test_module_importing_an_earlier_sibling_does_not_bring_its_task_back(
    load: Load, tmp_path: Path
) -> None:
    backend = tmp_path / "qubex"
    write(backend / "a_first.py", task_source("FirstDup", "DupTask", description="First."))
    write(backend / "b_second.py", task_source("SecondDup", "DupTask", description="Second."))
    write(backend / "c_imports.py", "from .a_first import FirstDup  # noqa: F401\n")

    assert load("qubex", tmp_path)["DupTask"].__name__ == "SecondDup"
    assert catalog_tasks(tmp_path)["DupTask"] == "Second."


def test_worker_and_catalog_skip_the_same_private_and_unimportable_entries(
    load: Load, tmp_path: Path
) -> None:
    backend = tmp_path / "qubex"
    write(backend / "public.py", task_source("PublicTask", "PublicTask"))
    write(backend / "_private.py", task_source("PrivateTask", "PrivateTask"))
    write(backend / "_helper" / "hidden.py", task_source("HelperDirTask", "HelperDirTask"))
    write(backend / "not-a-module.py", task_source("DashTask", "DashTask"))
    write(backend / "class.py", task_source("KeywordTask", "KeywordTask"))

    tasks = load("qubex", tmp_path)

    assert "PublicTask" in tasks
    assert not {"PrivateTask", "HelperDirTask", "DashTask", "KeywordTask"} & set(tasks)
    assert set(catalog_tasks(tmp_path)) == {"PublicTask"}


def test_a_directory_alone_defines_a_backend(load: Load, tmp_path: Path) -> None:
    write(
        tmp_path / "labsim" / "probe.py",
        textwrap.dedent(
            """
            from qdash.plugin_sdk import BaseTask


            class LabSimProbe(BaseTask):
                name = "LabSimProbe"
                task_type = "qubit"
                backend = "labsim"
            """
        ),
    )

    assert [task.__name__ for task in load("labsim", tmp_path).values()] == ["LabSimProbe"]


@pytest.mark.parametrize("order", [("qubex", "qubex_emulator"), ("qubex_emulator", "qubex")])
def test_task_for_another_backend_joins_it_without_replacing_its_tasks(
    load: Load, tmp_path: Path, caplog: pytest.LogCaptureFixture, order: tuple[str, str]
) -> None:
    write(tmp_path / "qubex_emulator" / "misplaced.py", task_source("Misplaced", "Misplaced"))
    write(tmp_path / "qubex_emulator" / "misplaced_t1.py", task_source("MisplacedT1", "CheckT1"))

    with caplog.at_level(logging.WARNING, logger=loader.__name__):
        load(order[0], tmp_path)
        backend_tasks(order[1])

    tasks = backend_tasks("qubex")
    assert tasks["Misplaced"].__name__ == "Misplaced"
    assert tasks["CheckT1"].__module__.startswith("qdash_qubex.")
    assert "is for backend 'qubex'" in caplog.text


def test_a_worker_process_loads_the_extra_paths_of_its_backend(tmp_path: Path) -> None:
    write(tmp_path / "qubex" / "auto.py", task_source("AutoLoaded", "AutoLoaded"))
    script = (
        "from qdash.workflow.calibtasks import backend_tasks\n"
        "print(backend_tasks('qubex')['AutoLoaded'].__module__)\n"
    )
    env = {**os.environ, "CALIB_TASKS_EXTRA_PATHS": str(tmp_path)}

    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        check=False,
        cwd=REPO_ROOT,
        env=env,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"{extension_package_name(tmp_path.resolve())}.qubex.auto"
