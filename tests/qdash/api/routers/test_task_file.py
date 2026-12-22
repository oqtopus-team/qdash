"""The ``/task-files`` endpoints list plugin tasks without importing the plugins.

Plugin task modules come from a backend's ``plugins.yaml`` ``task_modules`` and from the
``TaskSpec.modules`` of ``qdash.plugins`` plugins. The API locates their sources and parses
them, layered between the built-in catalog and ``CALIB_TASKS_EXTRA_PATHS`` as the workflow
loader registers them.
"""

from __future__ import annotations

import importlib
import sys
import textwrap
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qdash.api.dependencies import get_task_file_service
from qdash.api.lib.auth import get_current_active_user
from qdash.api.lib.task_catalog import load_bundled_task_catalog
from qdash.api.routers import task_file
from qdash.api.schemas.auth import User
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, PluginSpec, TaskSpec

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PREFIX = "qdash_task_file_router_probe"
# Top-level code a plugin may run on import; the catalog must never reach it.
IMPORT_TRAP = "import qibo\nraise RuntimeError('plugin code ran during catalog discovery')\n"


PARAMS_SOURCE = IMPORT_TRAP + textwrap.dedent(
    """
    from qdash.plugin_sdk import ParameterDef, Unit

    qubit_frequency = ParameterDef(
        name="qubit_frequency", unit=Unit.GHz, description="Qubit frequency"
    )
    t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
    """
)


def sdk_task(class_name: str, description: str) -> str:
    """Source of a task declared with the plugin SDK, preceded by the import trap.

    Its shared parameter definitions come from the ``params`` registry module.
    """
    return IMPORT_TRAP + textwrap.dedent(
        f"""
        from typing import ClassVar

        from qdash.plugin_sdk import (
            BaseTask,
            RunParameterSpec,
            TaskDocumentation,
            Unit,
            inputs,
            outputs,
        )
        from {PREFIX} import params


        class {class_name}(BaseTask):
            name = "{class_name}"
            backend = "lab"
            task_type = "qubit"
            documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
                description="{description}"
            )
            input_spec = inputs(params.qubit_frequency)
            output_spec = outputs(params.t1)
            run_spec = {{
                "shots": RunParameterSpec(unit=Unit.none, value_type="int", default=1024),
            }}
        """
    )


def plain_task(class_name: str, description: str) -> str:
    return textwrap.dedent(
        f'''
        class {class_name}:
            """{description}"""

            name = "{class_name}"
            task_type = "qubit"
        '''
    )


class Site:
    """A private ``plugins.yaml``, import root, and ``CALIB_TASKS_EXTRA_PATHS`` directory."""

    def __init__(self, root: Path, config_dir: Path, extra: Path) -> None:
        self.root = root
        self.config_dir = config_dir
        self.extra = extra

    def module(self, dotted: str, source: str = "", *, package: bool = False) -> None:
        parts = dotted.split(".")
        path = (
            self.root.joinpath(*parts, "__init__.py")
            if package
            else self.root.joinpath(*parts).with_suffix(".py")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        for depth in range(1, len(parts)):
            init = self.root.joinpath(*parts[:depth], "__init__.py")
            if not init.exists():
                init.write_text(IMPORT_TRAP, encoding="utf-8")
        path.write_text(source, encoding="utf-8")
        importlib.invalidate_caches()

    def local_task(self, backend: str, relative: str, source: str) -> None:
        path = self.extra / backend / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def plugins_yaml(self, content: str) -> None:
        (self.config_dir / "plugins.yaml").write_text(textwrap.dedent(content), encoding="utf-8")
        clear_cache()

    @staticmethod
    def task_plugin(backend: str, *modules: str) -> None:
        """Register a ``qdash.plugins`` plugin adding ``modules`` to ``backend``."""
        register_plugin(
            PluginSpec(
                id=f"{backend.replace('_', '-')}-router-extra",
                name=f"{backend} extra tasks",
                version="1",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                tasks=(TaskSpec(backend=backend, modules=modules),),
            )
        )


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Site]:
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH", "CALIB_TASKS_EXTRA_PATHS"):
        monkeypatch.delenv(name, raising=False)
    config_dir = tmp_path / "config"
    root = tmp_path / "site-packages"
    extra = tmp_path / "extra"
    (config_dir / "app").mkdir(parents=True)
    root.mkdir()
    extra.mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.syspath_prepend(str(root))
    env = Site(root, config_dir / "app", extra)
    clear_plugin_registry_cache()
    env.plugins_yaml("backends: {}\n")
    yield env
    clear_plugin_registry_cache()
    clear_cache()


@pytest.fixture
def client(site: Site) -> TestClient:
    app = FastAPI()
    app.include_router(task_file.router)
    service = TaskFileService(extra_paths=[site.extra])
    app.dependency_overrides[get_task_file_service] = lambda: service
    # The API mounts this router behind authentication; without X-Project-Id the task
    # list needs no project, so only the signed-in user is provided.
    app.dependency_overrides[get_current_active_user] = lambda: User(
        user_id="user-1", username="alice"
    )
    return TestClient(app)


def served(client: TestClient, backend: str) -> dict[str, dict[str, Any]]:
    response = client.get("/task-files/tasks", params={"backend": backend})
    assert response.status_code == 200, response.text
    return {task["name"]: task for task in response.json()["tasks"]}


def backend_names(client: TestClient) -> set[str]:
    response = client.get("/task-files/backends")
    assert response.status_code == 200, response.text
    return {backend["name"] for backend in response.json()["backends"]}


def assert_no_plugin_code_ran() -> None:
    assert not [name for name in sys.modules if name.startswith(PREFIX)]
    assert "qibo" not in sys.modules


def test_task_modules_and_task_specs_are_served_with_their_metadata(
    site: Site, client: TestClient
) -> None:
    site.module(f"{PREFIX}.params", PARAMS_SOURCE)
    site.module(f"{PREFIX}.tasks", IMPORT_TRAP, package=True)
    site.module(f"{PREFIX}.tasks.check_t1", sdk_task("LabCheckT1", "Measure T1."))
    site.module(f"{PREFIX}.extra", sdk_task("LabExtraT1", "Extra T1."), package=True)
    site.plugins_yaml(
        f"""
        backends:
          lab:
            task_modules: [{PREFIX}.tasks]
        """
    )
    site.task_plugin("lab", f"{PREFIX}.extra")

    assert "lab" in backend_names(client)
    tasks = served(client, "lab")

    assert set(tasks) == {"LabCheckT1", "LabExtraT1"}
    task = tasks["LabCheckT1"]
    assert task["task_type"] == "qubit"
    assert task["description"] == "Measure T1."
    assert task["documentation"]["description"] == "Measure T1."
    assert task["file_path"] == "check_t1.py"
    assert task["input_parameters"]["qubit_frequency"]["unit"] == "GHz"
    assert task["run_parameters"]["shots"]["value"] == 1024
    assert task["output_parameters"] == ["t1"]
    assert tasks["LabExtraT1"]["file_path"] == "__init__.py"
    assert_no_plugin_code_ran()


def test_local_paths_override_task_specs_over_task_modules_over_built_ins(
    site: Site, client: TestClient
) -> None:
    builtin = {str(task["name"]) for task in load_bundled_task_catalog()["backends"]["qubex"]}
    replaced = sorted(builtin)[:3]
    site.module(
        f"{PREFIX}.configured",
        "".join(plain_task(name, "task_modules") for name in replaced),
    )
    site.module(
        f"{PREFIX}.contributed", "".join(plain_task(name, "TaskSpec") for name in replaced[1:])
    )
    site.local_task("qubex", "local.py", plain_task(replaced[2], "local"))
    site.plugins_yaml(
        f"""
        backends:
          qubex:
            task_modules: [{PREFIX}.configured]
        """
    )
    site.task_plugin("qubex", f"{PREFIX}.contributed")

    tasks = served(client, "qubex")

    assert set(tasks) == builtin
    assert [tasks[name]["description"] for name in replaced] == [
        "task_modules",
        "TaskSpec",
        "local",
    ]
    assert_no_plugin_code_ran()


def test_unresolvable_plugin_modules_leave_other_backends_served(
    site: Site, client: TestClient
) -> None:
    site.module(f"{PREFIX}.ok", plain_task("LabOk", "Resolvable."))
    site.plugins_yaml(
        f"""
        backends:
          qubex:
            task_modules: [{PREFIX}_absent]
          lab:
            task_modules: [{PREFIX}_absent, "not a module", {PREFIX}.ok]
          broken:
            task_modules: [{PREFIX}_absent]
        """
    )
    site.task_plugin("broken", f"{PREFIX}_gone")
    builtin = {str(task["name"]) for task in load_bundled_task_catalog()["backends"]["qubex"]}

    assert set(served(client, "qubex")) == builtin
    assert set(served(client, "lab")) == {"LabOk"}
    backends = backend_names(client)
    assert {"qubex", "lab"} <= backends
    assert "broken" not in backends
    assert client.get("/task-files/tasks", params={"backend": "broken"}).status_code == 404
    assert_no_plugin_code_ran()
