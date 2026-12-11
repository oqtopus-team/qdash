"""The worker loads, orders, runs, and rolls back tasks built from functions."""

from __future__ import annotations

import importlib
import sys
import textwrap
import types
from importlib.metadata import EntryPoints
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendSpec, BaseTask, PluginSpec, TaskSpec
from qdash.plugin_sdk.functional import MODULE_TASKS_ATTRIBUTE
from qdash.workflow.calibtasks import ensure_backend_tasks_loaded, extensions, loader
from qdash.workflow.calibtasks.extensions import EXTENSION_PACKAGE_PREFIX, register_module_tasks

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PREFIX = "_qdash_test_functional"
BACKEND = "functional_lab"
# Function-built tasks never touch the backend, so any object stands in for one.
BACKEND_HANDLE: Any = object()

FUNCTION_TASKS = textwrap.dedent(
    """
    from qdash.plugin_sdk import OutputParameterSpec, calibration_task, make_task


    @calibration_task(
        name="LabPing",
        backend="functional_lab",
        output_spec={"latency": OutputParameterSpec(unit="ns")},
    )
    def lab_ping(backend, qid, *, task):
        \"\"\"Measure the round trip.\"\"\"
        return {"latency": float(len(qid)), "via": 1 if task.name == "LabPing" else 0}


    def _runner(index):
        def run(backend, qid):
            return {"index": index}

        return run


    for index, protocol in enumerate(("rabi", "ramsey")):
        make_task(_runner(index), name=f"Lab_{protocol}", backend="functional_lab")
    """
)


@pytest.fixture
def plugin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[types.SimpleNamespace]:
    """Give a test its own plugin import root, plugin registry, and loader state."""
    from qdash.common.config.loader import ConfigLoader
    from qdash.common.config.plugins import clear_cache

    config_dir = tmp_path / "config"
    plugin_root = tmp_path / "site-packages"
    for directory in (config_dir / "app", plugin_root):
        directory.mkdir(parents=True)
    (config_dir / "app" / "plugins.yaml").write_text("backends: {}\n")
    snapshot = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(loader, "_loaded_backends", set())
    monkeypatch.setattr(extensions, "_failed_modules", set())
    monkeypatch.delenv("CALIB_TASKS_EXTRA_PATHS", raising=False)
    monkeypatch.syspath_prepend(str(plugin_root))
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    clear_cache()

    def write_module(dotted: str, source: str) -> None:
        path = plugin_root.joinpath(*dotted.split(".")).with_suffix(".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        for parent in path.parent.relative_to(plugin_root).parents:
            (plugin_root / parent / "__init__.py").touch()
        (path.parent / "__init__.py").touch()
        path.write_text(source)
        importlib.invalidate_caches()

    def provide_backend(*modules: str) -> None:
        register_plugin(
            PluginSpec(
                id="functional-lab",
                name="Functional lab",
                version="1",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                backends=(
                    BackendSpec(
                        name=BACKEND, adapter="qdash.plugin_sdk:BaseBackend", task_modules=modules
                    ),
                ),
            )
        )

    def add_tasks(*modules: str) -> None:
        register_plugin(
            PluginSpec(
                id="functional-extra",
                name="Functional extra",
                version="1",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                tasks=(TaskSpec(backend=BACKEND, modules=modules),),
            )
        )

    yield types.SimpleNamespace(
        write_module=write_module, provide_backend=provide_backend, add_tasks=add_tasks
    )
    clear_cache()
    clear_plugin_registry_cache()
    BaseTask.registry.clear()
    BaseTask.registry.update(snapshot)
    for name in [
        name for name in sys.modules if name.startswith((PREFIX, EXTENSION_PACKAGE_PREFIX))
    ]:
        del sys.modules[name]


def lab_tasks() -> dict[str, type[BaseTask]]:
    return BaseTask.registry.get(BACKEND, {})


def test_function_tasks_load_and_run_like_class_tasks(plugin_env: types.SimpleNamespace) -> None:
    plugin_env.write_module(f"{PREFIX}.tasks", FUNCTION_TASKS)
    plugin_env.provide_backend(f"{PREFIX}.tasks")

    ensure_backend_tasks_loaded(BACKEND)

    tasks = lab_tasks()
    assert {"LabPing", "Lab_rabi", "Lab_ramsey"} <= set(tasks)
    assert all(tasks[name].__module__ == f"{PREFIX}.tasks" for name in ("LabPing", "Lab_rabi"))
    ping = tasks["LabPing"]()
    ping.preprocess(BACKEND_HANDLE, "12")
    result = ping.postprocess(BACKEND_HANDLE, "exec", ping.run(BACKEND_HANDLE, "12"), "12")
    assert {name: model.value for name, model in result.output_parameters.items()} == {
        "latency": 2.0,
        "via": 1,
    }
    assert result.output_parameters["latency"].unit == "ns"
    ramsey = tasks["Lab_ramsey"]()
    outputs = ramsey.postprocess(BACKEND_HANDLE, "exec", ramsey.run(BACKEND_HANDLE, "0"), "0")
    assert outputs.output_parameters["index"].value == 1


def test_later_module_function_tasks_win_even_when_imported_earlier(
    plugin_env: types.SimpleNamespace,
) -> None:
    # The first module imports the second, so the second's tasks register first; the declared
    # order still makes the second module's unnamed, loop-built task win.
    plugin_env.write_module(
        f"{PREFIX}.first",
        textwrap.dedent(
            f"""
            import {PREFIX}.second
            from qdash.plugin_sdk import make_task

            make_task(lambda b, q: None, name="Shared", backend="{BACKEND}", class_name="First")
            """
        ),
    )
    plugin_env.write_module(
        f"{PREFIX}.second",
        textwrap.dedent(
            f"""
            from qdash.plugin_sdk import make_task

            for _ in range(1):
                make_task(
                    lambda b, q: None, name="Shared", backend="{BACKEND}", class_name="Second"
                )
            """
        ),
    )
    plugin_env.provide_backend(f"{PREFIX}.first", f"{PREFIX}.second")

    ensure_backend_tasks_loaded(BACKEND)

    assert lab_tasks()["Shared"].__name__ == "Second"


def test_failed_import_rolls_back_function_tasks_and_retries(
    plugin_env: types.SimpleNamespace,
) -> None:
    broken = FUNCTION_TASKS + "\nraise RuntimeError('broken after building tasks')\n"
    plugin_env.write_module(f"{PREFIX}.tasks", broken)
    plugin_env.provide_backend(f"{PREFIX}.tasks")

    with pytest.raises(RuntimeError, match="broken after building tasks"):
        ensure_backend_tasks_loaded(BACKEND)

    assert not {"LabPing", "Lab_rabi", "Lab_ramsey"} & set(lab_tasks())
    assert f"{PREFIX}.tasks" not in sys.modules
    assert BACKEND not in loader._loaded_backends

    plugin_env.write_module(f"{PREFIX}.tasks", FUNCTION_TASKS)
    ensure_backend_tasks_loaded(BACKEND)

    assert {"LabPing", "Lab_rabi", "Lab_ramsey"} <= set(lab_tasks())


def test_custom_directory_function_tasks_override_plugin_tasks(
    plugin_env: types.SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin_env.write_module(f"{PREFIX}.tasks", FUNCTION_TASKS)
    plugin_env.provide_backend(f"{PREFIX}.tasks")
    custom = tmp_path / "custom" / BACKEND / "site_tasks.py"
    custom.parent.mkdir(parents=True)
    custom.write_text(
        textwrap.dedent(
            f"""
            from qdash.plugin_sdk import make_task

            for name in ("Lab_rabi",):
                make_task(lambda b, q: None, name=name, backend="{BACKEND}", class_name="SiteRabi")
            """
        )
    )
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", str(tmp_path / "custom"))

    ensure_backend_tasks_loaded(BACKEND)

    assert lab_tasks()["Lab_rabi"].__name__ == "SiteRabi"
    assert lab_tasks()["Lab_ramsey"].__module__ == f"{PREFIX}.tasks"


FUNCTION_THEN_CLASS = textwrap.dedent(
    f"""
    from qdash.plugin_sdk import BaseTask, calibration_task


    @calibration_task(name="Shared", backend="{BACKEND}")
    def generated(backend, qid):
        return None


    class Handwritten(BaseTask):
        name = "Shared"
        backend = "{BACKEND}"
    """
)
CLASS_THEN_FUNCTION = textwrap.dedent(
    f"""
    from qdash.plugin_sdk import BaseTask, make_task


    class Handwritten(BaseTask):
        name = "Shared"
        backend = "{BACKEND}"


    for _ in range(1):
        make_task(lambda b, q: None, name="Shared", backend="{BACKEND}", class_name="Generated")
    """
)


@pytest.mark.parametrize(
    ("source", "winner"),
    [(FUNCTION_THEN_CLASS, "Handwritten"), (CLASS_THEN_FUNCTION, "Generated")],
    ids=["function-then-class", "class-then-function"],
)
def test_the_later_definition_wins_across_class_and_function_tasks(
    plugin_env: types.SimpleNamespace, source: str, winner: str
) -> None:
    plugin_env.write_module(f"{PREFIX}.mixed", source)
    plugin_env.provide_backend(f"{PREFIX}.mixed")

    ensure_backend_tasks_loaded(BACKEND)
    assert lab_tasks()["Shared"].__name__ == winner

    BaseTask.registry[BACKEND]["Shared"] = BaseTask
    register_module_tasks(sys.modules[f"{PREFIX}.mixed"])
    assert lab_tasks()["Shared"].__name__ == winner


HOST_TASKS = textwrap.dedent(
    f"""
    from qdash.plugin_sdk import make_task

    make_task(lambda b, q: None, name="HostTask", backend="{BACKEND}")
    """
)
GHOST_TASK = textwrap.dedent(
    f"""
    from qdash.plugin_sdk import make_task

    make_task(lambda b, q: None, name="Ghost", backend="{BACKEND}", module="{PREFIX}.host")
    raise RuntimeError("broken after building a task for another module")
    """
)


def assert_host_has_no_ghost() -> None:
    host = sys.modules[f"{PREFIX}.host"]
    assert list(vars(host)[MODULE_TASKS_ATTRIBUTE]) == [(BACKEND, "HostTask")]
    assert "Ghost" not in lab_tasks()
    register_module_tasks(host)
    assert "Ghost" not in lab_tasks()
    assert "HostTask" in lab_tasks()


def test_rollback_forgets_tasks_a_failed_module_built_for_a_loaded_module(
    plugin_env: types.SimpleNamespace,
) -> None:
    plugin_env.write_module(f"{PREFIX}.host", HOST_TASKS)
    plugin_env.write_module(f"{PREFIX}.ghost", GHOST_TASK)
    plugin_env.provide_backend(f"{PREFIX}.host")
    plugin_env.add_tasks(f"{PREFIX}.ghost")

    with pytest.raises(RuntimeError, match="broken after building"):
        ensure_backend_tasks_loaded(BACKEND)

    assert_host_has_no_ghost()


def test_custom_directory_rollback_forgets_tasks_built_for_a_loaded_module(
    plugin_env: types.SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin_env.write_module(f"{PREFIX}.host", HOST_TASKS)
    plugin_env.provide_backend(f"{PREFIX}.host")
    custom = tmp_path / "custom" / BACKEND / "ghost.py"
    custom.parent.mkdir(parents=True)
    custom.write_text(GHOST_TASK)
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", str(tmp_path / "custom"))

    ensure_backend_tasks_loaded(BACKEND)

    assert_host_has_no_ghost()
