"""Custom calibration tasks load from CALIB_TASKS_EXTRA_PATHS next to the built-in tasks."""

from __future__ import annotations

import importlib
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
from qdash.plugin_sdk import BaseTask
from qdash.workflow.calibtasks import ensure_backend_tasks_loaded, extensions, inherit_backend_tasks
from qdash.workflow.calibtasks.extensions import (
    EXTENSION_PACKAGE_PREFIX,
    extension_package_name,
    load_custom_tasks,
    register_module_tasks,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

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
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Restore the task registry and drop extension modules a test imported."""
    ensure_backend_tasks_loaded("qubex_emulator")
    snapshot = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    monkeypatch.setattr(extensions, "_failed_modules", set())
    monkeypatch.delenv("CALIB_TASKS_EXTRA_PATHS", raising=False)
    yield
    BaseTask.registry.clear()
    BaseTask.registry.update(snapshot)
    for name in [name for name in sys.modules if name.startswith(EXTENSION_PACKAGE_PREFIX)]:
        del sys.modules[name]


def test_registers_tasks_from_each_root_under_their_backend(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    write(first / "qubex" / "lab" / "sweep.py", task_source("LabSweep", "LabSweep"))
    write(
        second / "qubex_emulator" / "probe.py",
        task_source("LabProbe", "LabProbe", base="QubexEmulatorTask"),
    )

    load = load_custom_tasks([first, second])

    assert BaseTask.registry["qubex"]["LabSweep"].__name__ == "LabSweep"
    assert BaseTask.registry["qubex_emulator"]["LabProbe"].__name__ == "LabProbe"
    assert load.roots == [first.resolve(), second.resolve()]
    assert load.modules == [
        f"{extension_package_name(first.resolve())}.qubex.lab.sweep",
        f"{extension_package_name(second.resolve())}.qubex_emulator.probe",
    ]
    assert [(item.backend, item.name, item.replaced) for item in load.registrations] == [
        ("qubex", "LabSweep", None),
        ("qubex_emulator", "LabProbe", None),
    ]
    assert not any(name.startswith("qdash.workflow.calibtasks.") for name in load.modules)


def test_reads_roots_from_calib_tasks_extra_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    write(first / "qubex" / "a.py", task_source("EnvTaskA", "EnvTaskA"))
    write(second / "qubex" / "b.py", task_source("EnvTaskB", "EnvTaskB"))
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", os.pathsep.join([str(first), "", str(second)]))

    load = load_custom_tasks()

    assert load.roots == [first.resolve(), second.resolve()]
    assert {"EnvTaskA", "EnvTaskB"} <= set(BaseTask.registry["qubex"])


def test_missing_and_empty_roots_load_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    missing = tmp_path / "missing"
    empty = tmp_path / "empty"
    empty.mkdir()
    before = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}

    with caplog.at_level(logging.INFO, logger=extensions.__name__):
        load = load_custom_tasks([missing, empty])

    assert load.missing_roots == [missing.resolve()]
    assert load.roots == [empty.resolve()]
    assert load.modules == []
    assert BaseTask.registry == before
    assert "does not exist" in caplog.text


def test_backends_limit_loading_to_their_directories(tmp_path: Path) -> None:
    write(tmp_path / "qubex" / "scoped.py", task_source("ScopedQubex", "ScopedQubex"))
    write(
        tmp_path / "qubex_emulator" / "scoped.py",
        task_source("ScopedEmulator", "ScopedEmulator", base="QubexEmulatorTask"),
    )

    emulator_only = load_custom_tasks([tmp_path], backends={"qubex_emulator"})
    rest = load_custom_tasks([tmp_path])

    assert [item.name for item in emulator_only.registrations] == ["ScopedEmulator"]
    assert [item.name for item in rest.registrations] == ["ScopedQubex"]


def test_loading_twice_imports_each_module_once(tmp_path: Path) -> None:
    write(tmp_path / "qubex" / "once.py", task_source("OnceTask", "OnceTask"))

    first = load_custom_tasks([tmp_path])
    registered = BaseTask.registry["qubex"]["OnceTask"]
    second = load_custom_tasks([tmp_path])

    assert len(first.modules) == 1
    assert second.modules == []
    assert second.registrations == []
    assert BaseTask.registry["qubex"]["OnceTask"] is registered


def test_custom_task_replaces_built_in_task_and_emulator_backend_follows(tmp_path: Path) -> None:
    borrowed = next(
        name for name in get_tasks("qubex_emulator") if name in BaseTask.registry["qubex"]
    )
    built_in = BaseTask.registry["qubex"][borrowed]
    write(tmp_path / "qubex" / "override.py", task_source("Override", borrowed))

    load = load_custom_tasks([tmp_path])
    inherit_backend_tasks("qubex_emulator")

    custom = BaseTask.registry["qubex"][borrowed]
    assert custom is not built_in
    assert load.overrides[0].replaced == f"{built_in.__module__}.{built_in.__qualname__}"
    assert BaseTask.registry["qubex_emulator"][borrowed] is custom
    assert BaseTask.registry["qubex_emulator"]["QubexEmulatorBringUp"].backend == "qubex_emulator"


def test_later_root_replaces_earlier_root(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    write(first / "qubex" / "tasks.py", task_source("FirstVersion", "SharedTask"))
    write(second / "qubex" / "tasks.py", task_source("SecondVersion", "SharedTask"))

    load = load_custom_tasks([first, second])

    assert BaseTask.registry["qubex"]["SharedTask"].__name__ == "SecondVersion"
    # The same relative file in two roots imports as two distinct modules.
    assert len(set(load.modules)) == 2
    assert load.overrides[0].module == load.modules[1]


def test_modules_can_import_siblings_and_private_helpers(tmp_path: Path) -> None:
    backend = tmp_path / "qubex"
    write(backend / "_helpers.py", "DEFAULT_NAME = 'HelperNamedTask'\n")
    write(
        backend / "uses_helper.py",
        textwrap.dedent(
            """
            from qdash_qubex.tasks.base import QubexTask

            from ._helpers import DEFAULT_NAME


            class HelperNamedTask(QubexTask):
                name = DEFAULT_NAME
                task_type = "qubit"
            """
        ),
    )

    load = load_custom_tasks([tmp_path])

    assert "HelperNamedTask" in BaseTask.registry["qubex"]
    # The helper is imported by the task module, never loaded as a task module itself.
    assert [module.rsplit(".", 1)[-1] for module in load.modules] == ["uses_helper"]


def test_skips_hidden_private_and_unimportable_entries(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(tmp_path / "qubex" / ".hidden.py", "raise RuntimeError('hidden')\n")
    write(tmp_path / "qubex" / "__pycache__" / "x.py", "raise RuntimeError('cache')\n")
    write(tmp_path / "qubex" / "_private" / "x.py", "raise RuntimeError('private')\n")
    write(tmp_path / "qubex" / "not-a-module.py", "raise RuntimeError('dash')\n")
    write(tmp_path / "_backend" / "x.py", "raise RuntimeError('private backend')\n")
    write(tmp_path / "README.py", "raise RuntimeError('root file')\n")

    with caplog.at_level(logging.WARNING, logger=extensions.__name__):
        load = load_custom_tasks([tmp_path])

    assert load.modules == []
    assert load.failed_modules == {}
    assert "not-a-module.py" in caplog.text


def test_failing_module_is_rolled_back_and_not_retried(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(
        tmp_path / "qubex" / "a_broken.py",
        task_source("HalfRegistered", "HalfRegistered") + "\nraise RuntimeError('boom')\n",
    )
    write(tmp_path / "qubex" / "b_working.py", task_source("StillLoaded", "StillLoaded"))

    with caplog.at_level(logging.ERROR, logger=extensions.__name__):
        first = load_custom_tasks([tmp_path])
    second = load_custom_tasks([tmp_path])

    assert "HalfRegistered" not in BaseTask.registry["qubex"]
    assert "StillLoaded" in BaseTask.registry["qubex"]
    assert list(first.failed_modules.values()) == ["RuntimeError: boom"]
    assert second.failed_modules == {}
    assert second.modules == []
    assert "a_broken.py" in caplog.text


def test_failed_module_does_not_lose_a_sibling_it_imported(tmp_path: Path) -> None:
    backend = tmp_path / "qubex"
    write(backend / "z_good.py", task_source("GoodSibling", "GoodSibling"))
    write(
        backend / "a_broken.py",
        task_source("PartialTask", "PartialTask")
        + "\nfrom . import z_good  # noqa: E402\n\nraise RuntimeError('boom')\n",
    )

    load = load_custom_tasks([tmp_path])

    assert "PartialTask" not in BaseTask.registry["qubex"]
    good = BaseTask.registry["qubex"]["GoodSibling"]
    assert good.__module__ == f"{extension_package_name(tmp_path.resolve())}.qubex.z_good"
    assert [module.rsplit(".", 1)[-1] for module in load.modules] == ["z_good"]
    assert load_custom_tasks([tmp_path]).registrations == []
    assert BaseTask.registry["qubex"]["GoodSibling"] is good


def test_worker_and_catalog_keep_the_same_duplicate_declaration(tmp_path: Path) -> None:
    backend = tmp_path / "qubex"
    write(backend / "a_first.py", task_source("FirstDup", "DupTask", description="First."))
    write(backend / "nested" / "b.py", task_source("NestedDup", "DupTask", description="Nested."))
    write(backend / "z_last.py", task_source("LastDup", "DupTask", description="Last."))

    load_custom_tasks([tmp_path])

    # Relative path order: a_first.py, nested/b.py, z_last.py; the last one wins in both.
    assert BaseTask.registry["qubex"]["DupTask"].__name__ == "LastDup"
    assert catalog_tasks(tmp_path)["DupTask"] == "Last."


def test_module_imported_by_an_earlier_sibling_still_wins_in_path_order(
    tmp_path: Path,
) -> None:
    backend = tmp_path / "qubex"
    write(backend / "z_last.py", task_source("LastDup", "DupTask", description="Last."))
    write(
        backend / "a_first.py",
        "from . import z_last  # noqa: F401\n"
        + task_source("FirstDup", "DupTask", description="First."),
    )

    load = load_custom_tasks([tmp_path])

    assert BaseTask.registry["qubex"]["DupTask"].__name__ == "LastDup"
    assert catalog_tasks(tmp_path)["DupTask"] == "Last."
    assert [module.rsplit(".", 1)[-1] for module in load.modules] == ["a_first", "z_last"]
    # A later call re-registers nothing, so it cannot undo another root's replacement.
    assert load_custom_tasks([tmp_path]).registrations == []


def test_worker_and_catalog_skip_the_same_private_and_unimportable_entries(
    tmp_path: Path,
) -> None:
    backend = tmp_path / "qubex"
    write(backend / "public.py", task_source("PublicTask", "PublicTask"))
    write(backend / "_private.py", task_source("PrivateTask", "PrivateTask"))
    write(backend / "_helper" / "hidden.py", task_source("HelperDirTask", "HelperDirTask"))
    write(backend / "not-a-module.py", task_source("DashTask", "DashTask"))
    write(backend / "class.py", task_source("KeywordTask", "KeywordTask"))

    load_custom_tasks([tmp_path])

    hidden = {"PrivateTask", "HelperDirTask", "DashTask", "KeywordTask"}
    assert "PublicTask" in BaseTask.registry["qubex"]
    assert not hidden & set(BaseTask.registry["qubex"])
    assert set(catalog_tasks(tmp_path)) == {"PublicTask"}


def test_new_backend_directory_creates_its_registry(tmp_path: Path) -> None:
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

    load_custom_tasks([tmp_path])

    assert BaseTask.registry["labsim"]["LabSimProbe"].__name__ == "LabSimProbe"


def test_task_under_another_backend_directory_is_reported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(tmp_path / "qubex_emulator" / "misplaced.py", task_source("Misplaced", "Misplaced"))

    with caplog.at_level(logging.WARNING, logger=extensions.__name__):
        load_custom_tasks([tmp_path])

    assert "Misplaced" in BaseTask.registry["qubex"]
    assert "registers for backend 'qubex'" in caplog.text


def test_ensuring_a_backend_loads_its_extra_paths(tmp_path: Path) -> None:
    """Workers see custom tasks from the environment once they ask for the backend."""
    write(tmp_path / "qubex" / "auto.py", task_source("AutoLoaded", "AutoLoaded"))
    script = (
        "from qdash.plugin_sdk import BaseTask\n"
        "from qdash.workflow.calibtasks import ensure_backend_tasks_loaded\n"
        "ensure_backend_tasks_loaded('qubex')\n"
        "print(BaseTask.registry['qubex']['AutoLoaded'].__module__)\n"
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


def test_reregistering_keeps_the_last_created_task_when_a_class_name_is_rebound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Rebinding ``First`` keeps its original key position in the module namespace, so
    # namespace order alone would let ``Second`` win on re-registration.
    module_name = "qdash_test_rebound_tasks"
    source = textwrap.dedent(
        """
        from qdash.plugin_sdk import BaseTask


        class _Task(BaseTask):
            backend = "rebound_backend"
            task_type = "qubit"

            def preprocess(self, backend, qid):
                return None

            def run(self, backend, qid):
                return None

            def postprocess(self, backend, execution_id, run_result, qid):
                return None


        class First(_Task):
            name = "Shared"


        class Second(_Task):
            name = "Shared"


        class First(_Task):
            name = "Shared"
        """
    )
    write(tmp_path / f"{module_name}.py", source)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, module_name, raising=False)
    module = importlib.import_module(module_name)
    winner = module.First
    assert BaseTask.registry["rebound_backend"]["Shared"] is winner

    BaseTask.registry["rebound_backend"].clear()
    register_module_tasks(module)

    assert BaseTask.registry["rebound_backend"]["Shared"] is winner
