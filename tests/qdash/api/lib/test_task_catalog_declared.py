"""Plugins list tasks the source parser cannot see through declared catalogs."""

from __future__ import annotations

import importlib
import json
import logging
import sys
import textwrap
from typing import TYPE_CHECKING

import pytest
from fastapi import HTTPException

from qdash.api.lib.backend_manifest import clear_backend_manifest_cache
from qdash.api.lib.task_catalog import (
    clear_declared_catalog_cache,
    declared,
    discover_tasks,
    parse_task_catalog,
    plugin_backends,
    plugin_task_layers,
)
from qdash.api.lib.task_catalog.plugins import (
    TASK_CATALOG_SOURCE,
    TASK_SPEC_CATALOG_SOURCE,
    PluginTaskCatalog,
    PluginTaskSource,
)
from qdash.api.schemas.task_file import TaskInfo
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache
from qdash.common.plugins import (
    clear_plugin_registry_cache,
    collect_plugin_diagnostics,
    register_plugin,
)
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendManifest,
    BackendSpec,
    BaseTask,
    PluginSpec,
    TaskSpec,
    build_plugin_task_catalog,
    task_catalog_entry_from_task,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PREFIX = "qdash_declared_catalog_plugin"
BACKEND = "declared_lab"

# Builds task classes at run time: the source parser finds no task class here.
GENERATED_TASKS = textwrap.dedent(
    f"""
    from qdash.plugin_sdk import (
        BaseTask,
        InputParameterSpec,
        OutputParameterSpec,
        RunParameterSpec,
        build_plugin_task_catalog,
        task_catalog_entry_from_task,
    )


    def generate(class_name, task_name, doc=None, **specs):
        attributes = {{"__module__": __name__, "__doc__": doc, "name": task_name}}
        attributes.update(backend="{BACKEND}", task_type="qubit", **specs)
        return type(class_name, (BaseTask,), attributes)


    LAB_RABI = generate(
        "LabRabiTask",
        "LabRabi",
        "Measure Rabi oscillations.",
        input_spec={{"qubit_frequency": InputParameterSpec.required_database(unit="GHz")}},
        run_spec={{"shots": RunParameterSpec(value_type="int", default=512)}},
        output_spec={{"rabi_amplitude": OutputParameterSpec()}},
    )
    GENERATED = [generate(f"Lab_{{p}}", f"Lab_{{p}}") for p in ("ramsey", "echo")]
    TASKS = [LAB_RABI, *GENERATED]


    def entries():
        return [task_catalog_entry_from_task(task) for task in TASKS]


    DOCUMENT = build_plugin_task_catalog("{BACKEND}", TASKS)
    """
)


class Env:
    def __init__(self, root: Path, config_dir: Path) -> None:
        self.root = root
        self.config_dir = config_dir

    def module(self, dotted: str, source: str) -> Path:
        path = self.root.joinpath(*dotted.split(".")).with_suffix(".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        for depth in range(1, len(dotted.split("."))):
            init = self.root.joinpath(*dotted.split(".")[:depth], "__init__.py")
            if not init.exists():
                init.write_text("", encoding="utf-8")
        path.write_text(source, encoding="utf-8")
        importlib.invalidate_caches()
        return path

    def plugins_yaml(self, content: str) -> None:
        (self.config_dir / "plugins.yaml").write_text(textwrap.dedent(content), encoding="utf-8")
        clear_cache()

    @staticmethod
    def backend_plugin(task_catalog: str | None, *modules: str, plugin_id: str = "lab") -> None:
        register_plugin(
            PluginSpec(
                id=plugin_id,
                name="Declared lab",
                version="1",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                backends=(
                    BackendSpec(
                        name=BACKEND,
                        adapter=f"{PREFIX}.backend:Backend",
                        task_modules=modules,
                        task_catalog=task_catalog,
                    ),
                ),
            )
        )

    @staticmethod
    def task_plugin(plugin_id: str, module: str, catalog: str | None) -> None:
        register_plugin(
            PluginSpec(
                id=plugin_id,
                name=plugin_id,
                version="1",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                tasks=(TaskSpec(backend=BACKEND, modules=(module,), catalog=catalog),),
            )
        )


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH", "CALIB_TASKS_EXTRA_PATHS"):
        monkeypatch.delenv(name, raising=False)
    config_dir = tmp_path / "config"
    root = tmp_path / "site-packages"
    (config_dir / "app").mkdir(parents=True)
    root.mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.syspath_prepend(str(root))
    registry = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    environment = Env(root, config_dir / "app")
    clear_plugin_registry_cache()
    clear_backend_manifest_cache()
    clear_declared_catalog_cache()
    environment.plugins_yaml("backends: {}\n")
    yield environment
    clear_plugin_registry_cache()
    clear_backend_manifest_cache()
    clear_declared_catalog_cache()
    clear_cache()
    BaseTask.registry.clear()
    BaseTask.registry.update(registry)
    for name in [name for name in sys.modules if name.startswith(PREFIX)]:
        del sys.modules[name]


def listed(extra_paths: list[Path] | None = None) -> dict[str, TaskInfo]:
    service = TaskFileService(extra_paths=extra_paths or [])
    return {task.name: task for task in service.list_task_info(BACKEND).tasks}


@pytest.mark.parametrize("attribute", ["TASKS", "entries", "DOCUMENT", "catalog_path"])
def test_backend_catalog_lists_generated_tasks_without_a_manifest(env: Env, attribute: str) -> None:
    env.module(f"{PREFIX}.tasks", GENERATED_TASKS)
    env.module(f"{PREFIX}.catalog", "catalog_path = 'task_catalog.json'\n")
    (env.root / PREFIX / "task_catalog.json").write_text(
        json.dumps(_written_catalog(env)), encoding="utf-8"
    )
    module = "catalog" if attribute == "catalog_path" else "tasks"
    env.backend_plugin(f"{PREFIX}.{module}:{attribute}", f"{PREFIX}.tasks")

    tasks = listed()

    assert set(tasks) == {"LabRabi", "Lab_ramsey", "Lab_echo"}
    rabi = tasks["LabRabi"]
    assert (rabi.class_name, rabi.task_type, rabi.description) == (
        "LabRabiTask",
        "qubit",
        "Measure Rabi oscillations.",
    )
    assert rabi.run_parameters == {"shots": {"value_type": "int", "value": 512}}
    assert rabi.input_parameters["qubit_frequency"]["resolution"] == "database_required"
    assert rabi.output_parameters == ["rabi_amplitude"]
    service = TaskFileService(extra_paths=[])
    assert BACKEND in {backend.name for backend in service.list_backends().backends}
    assert set(service.task_names(BACKEND)) == set(tasks)


def _written_catalog(env: Env) -> dict[str, object]:
    """Import the tasks once, as a plugin's build step would, and return their catalog."""
    module = importlib.import_module(f"{PREFIX}.tasks")
    document: dict[str, object] = dict(module.DOCUMENT)
    del sys.modules[f"{PREFIX}.tasks"]
    return document


def test_declared_catalog_replaces_parsing_of_the_backend_modules(env: Env) -> None:
    env.module(f"{PREFIX}.tasks", GENERATED_TASKS)
    env.backend_plugin(f"{PREFIX}.tasks:TASKS", f"{PREFIX}.tasks")

    layers = plugin_task_layers(BACKEND)

    assert layers == [PluginTaskCatalog(BACKEND, f"{PREFIX}.tasks:TASKS", TASK_CATALOG_SOURCE)]
    assert BACKEND in plugin_backends()


def test_task_spec_catalog_overlays_a_backend_in_plugin_order(env: Env, tmp_path: Path) -> None:
    env.module(
        f"{PREFIX}.base",
        textwrap.dedent(
            """
            class LabBase:
                \"\"\"Base task.\"\"\"

                name = "LabBase"
                task_type = "qubit"


            class Lab_echo:
                \"\"\"Replaced by the declared catalog.\"\"\"

                name = "Lab_echo"
                task_type = "system"
            """
        ),
    )
    env.module(f"{PREFIX}.tasks", GENERATED_TASKS)
    env.module(f"{PREFIX}.later", "")
    env.backend_plugin(None, f"{PREFIX}.base")
    env.task_plugin("a-extra", f"{PREFIX}.tasks", f"{PREFIX}.tasks:entries")
    env.task_plugin("b-extra", f"{PREFIX}.later", None)
    extra = tmp_path / "extra" / BACKEND / "site.py"
    extra.parent.mkdir(parents=True)
    extra.write_text(
        'class Site:\n    """Site wins."""\n\n    name = "Lab_ramsey"\n    task_type = "mux"\n',
        encoding="utf-8",
    )

    layers = plugin_task_layers(BACKEND)
    tasks = listed(extra_paths=[tmp_path / "extra"])

    assert [type(layer) for layer in layers] == [
        PluginTaskSource,
        PluginTaskCatalog,
        PluginTaskSource,
    ]
    assert layers[1].source == TASK_SPEC_CATALOG_SOURCE
    assert set(tasks) == {"LabBase", "LabRabi", "Lab_ramsey", "Lab_echo"}
    assert tasks["Lab_echo"].task_type == "qubit"
    assert (tasks["Lab_ramsey"].task_type, tasks["Lab_ramsey"].description) == ("mux", "Site wins.")


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("def build():\n    raise RuntimeError('secret-token')\n", "RuntimeError"),
        ("build = 42\n", "not a path"),
        ("build = [{'name': 'NoClass'}]\n", "malformed"),
        ("build = {'version': 2, 'backends': {}}\n", "unsupported catalog version"),
        ("build = {'version': 1, 'backends': {'other': []}}\n", "does not list backend"),
        ("build = 'missing.json'\n", "missing.json"),
    ],
)
def test_a_broken_catalog_is_skipped_without_hiding_other_plugins(
    env: Env, caplog: pytest.LogCaptureFixture, source: str, message: str
) -> None:
    env.module(f"{PREFIX}.tasks", GENERATED_TASKS)
    env.module(f"{PREFIX}.broken", source)
    env.backend_plugin(f"{PREFIX}.tasks:TASKS", f"{PREFIX}.tasks")
    env.task_plugin("broken-extra", f"{PREFIX}.broken", f"{PREFIX}.broken:build")

    with caplog.at_level(logging.WARNING, logger=declared.__name__):
        tasks = listed()

    assert set(tasks) == {"LabRabi", "Lab_ramsey", "Lab_echo"}
    assert f"{PREFIX}.broken:build" in caplog.text
    assert message in caplog.text
    assert "secret-token" not in caplog.text


def test_a_catalog_that_fails_to_import_leaves_the_backend_unlisted(env: Env) -> None:
    env.backend_plugin(f"{PREFIX}.absent:TASKS")

    assert BACKEND not in plugin_backends()
    assert listed() == {}


def test_declared_entries_match_the_source_parser(env: Env, tmp_path: Path) -> None:
    source = textwrap.dedent(
        """
        from typing import ClassVar

        from qdash.plugin_sdk import (
            BaseTask,
            InputParameterSpec,
            OutputParameterSpec,
            RunParameterSpec,
            TaskDocumentation,
            Unit,
        )


        class LabT1(BaseTask):
            \"\"\"Unused docstring.\"\"\"

            name = "LabT1"
            backend = "declared_lab"
            task_type = "qubit"
            documentation: ClassVar = TaskDocumentation(
                description="Measures T1.", prerequisites=("LabRabi",)
            )
            input_spec: ClassVar = {
                "qubit_frequency": InputParameterSpec.required_database(
                    unit=Unit.GHz, description="Qubit frequency"
                ),
                "drive": InputParameterSpec.default_only(default=0.2, user_override="forbidden"),
            }
            run_spec: ClassVar = {
                "shots": RunParameterSpec(value_type="int", default=1024, description="Shots"),
                "delays": RunParameterSpec(value_type="np.linspace", default=(0, 100, 51)),
            }
            output_spec: ClassVar = {"t1": OutputParameterSpec(unit=Unit.us)}
        """
    )
    task_dir = tmp_path / "parsed" / BACKEND
    task_dir.mkdir(parents=True)
    (task_dir / "t1.py").write_text(source, encoding="utf-8")
    env.module(f"{PREFIX}.t1", source)
    task_class = importlib.import_module(f"{PREFIX}.t1").LabT1

    parsed = discover_tasks(tmp_path / "parsed", task_dir).tasks
    catalog = parse_task_catalog(build_plugin_task_catalog(BACKEND, [task_class]))
    entry = task_catalog_entry_from_task(task_class, file_path="t1.py")

    assert catalog["backends"][BACKEND] == [
        task_catalog_entry_from_task(task_class).to_catalog_dict()
    ]
    # Published catalogs are JSON, where the parser's tuples become lists.
    assert TaskInfo.model_validate(entry.to_catalog_dict()) == TaskInfo.model_validate_json(
        parsed[0].model_dump_json()
    )


def _task_class_source(class_name: str) -> str:
    return textwrap.dedent(
        f"""
        from qdash.plugin_sdk import BaseTask


        class {class_name}(BaseTask):
            \"\"\"Measure {class_name}.\"\"\"

            name = "{class_name}"
            backend = "{BACKEND}"
            task_type = "qubit"
        """
    )


def test_declared_task_classes_keep_their_source_file_paths(env: Env) -> None:
    env.module(f"{PREFIX}.tasks.one_qubit_coarse.check_t1", _task_class_source("LabT1"))
    env.module(
        f"{PREFIX}.tasks.measurement.readout_classification",
        _task_class_source("LabReadoutClassification"),
    )
    env.module(
        f"{PREFIX}.tasks.__init__",
        textwrap.dedent(
            f"""
            from qdash.plugin_sdk import BaseTask
            from {PREFIX}.tasks.measurement.readout_classification import (
                LabReadoutClassification,
            )
            from {PREFIX}.tasks.one_qubit_coarse.check_t1 import LabT1

            # Built at run time: no class statement defines it.
            LabGenerated = type(
                "LabGenerated",
                (BaseTask,),
                {{"__module__": __name__, "name": "LabGenerated", "backend": "{BACKEND}"}},
            )
            TASKS = (LabT1, LabGenerated, LabReadoutClassification)
            """
        ),
    )
    env.backend_plugin(f"{PREFIX}.tasks:TASKS", f"{PREFIX}.tasks")

    tasks = listed()
    by_file_path = TaskFileService(extra_paths=[]).list_task_info(BACKEND, sort_order="file_path")

    assert {name: task.file_path for name, task in tasks.items()} == {
        "LabT1": "one_qubit_coarse/check_t1.py",
        "LabReadoutClassification": "measurement/readout_classification.py",
        "LabGenerated": "",
    }
    assert [task.name for task in by_file_path.tasks] == [
        "LabGenerated",
        "LabReadoutClassification",
        "LabT1",
    ]


def test_declared_task_file_paths_are_relative_to_the_catalog_module(env: Env) -> None:
    env.module(f"{PREFIX}.lab.t1", _task_class_source("LabT1"))
    env.module(f"{PREFIX}.elsewhere", _task_class_source("LabElsewhere"))
    env.module(
        f"{PREFIX}.lab.catalog",
        f"from {PREFIX}.elsewhere import LabElsewhere\n"
        f"from {PREFIX}.lab.t1 import LabT1\n\n"
        "TASKS = [LabT1, LabElsewhere]\n",
    )
    env.backend_plugin(f"{PREFIX}.lab.catalog:TASKS", f"{PREFIX}.lab.t1", f"{PREFIX}.elsewhere")

    tasks = listed()

    # A plain module's directory is the root; a class outside it publishes no path.
    assert tasks["LabT1"].file_path == "t1.py"
    assert tasks["LabElsewhere"].file_path == ""


def test_generated_declared_tasks_have_no_file_path(env: Env) -> None:
    env.module(f"{PREFIX}.tasks", GENERATED_TASKS)
    env.backend_plugin(f"{PREFIX}.tasks:TASKS", f"{PREFIX}.tasks")

    assert {task.file_path for task in listed().values()} == {""}


def test_diagnostics_check_declared_catalog_modules(env: Env) -> None:
    env.module(f"{PREFIX}.tasks", "")
    env.backend_plugin(f"{PREFIX}.missing_catalog:TASKS", f"{PREFIX}.tasks")
    env.task_plugin("extra", f"{PREFIX}.tasks", f"{PREFIX}.tasks:entries")

    report = collect_plugin_diagnostics(check_modules=True)

    missing = [issue for issue in report.issues if issue.code == "module_not_found"]
    assert [issue.source for issue in missing if PREFIX in issue.message] == [
        f"qdash.plugins plugin 'lab' backend {BACKEND!r} adapter",
        f"qdash.plugins plugin 'lab' backend {BACKEND!r} task catalog",
    ]


def test_declared_catalog_tasks_follow_opt_out_exposure(env: Env) -> None:
    env.module(f"{PREFIX}.tasks", GENERATED_TASKS)
    env.backend_plugin(f"{PREFIX}.tasks:TASKS", f"{PREFIX}.tasks")

    service = TaskFileService(extra_paths=[])
    assert {task.name for task in service.list_task_info(BACKEND).tasks if task.enabled} == {
        "LabRabi",
        "Lab_ramsey",
        "Lab_echo",
    }
    assert set(service.enabled_task_names(BACKEND)) == {"LabRabi", "Lab_ramsey", "Lab_echo"}

    env.plugins_yaml(
        f"""
        backends:
          {BACKEND}:
            disabled_tasks: [Lab_echo]
        """
    )

    tasks = {task.name: task for task in service.list_task_info(BACKEND).tasks}
    assert set(tasks) == {"LabRabi", "Lab_ramsey", "Lab_echo"}
    assert not tasks["Lab_echo"].enabled
    assert set(service.enabled_task_names(BACKEND)) == {"LabRabi", "Lab_ramsey"}
    enabled_only = service.list_task_info(BACKEND, enabled_only=True).tasks
    assert {task.name for task in enabled_only} == {"LabRabi", "Lab_ramsey"}


MIRROR = "declared_mirror"


def borrower_plugin(lender: str) -> None:
    """Register a backend with no task source of its own that inherits ``lender``'s tasks."""
    register_plugin(
        PluginSpec(
            id="mirror",
            name="Mirror",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name=MIRROR,
                    adapter=f"{PREFIX}.backend:Backend",
                    manifest=BackendManifest(name=MIRROR, inherits_tasks_from=lender),
                ),
            ),
        )
    )
    clear_backend_manifest_cache()


def test_inheritance_only_backend_lists_its_lenders_catalog_tasks(env: Env) -> None:
    env.module(f"{PREFIX}.tasks", GENERATED_TASKS)
    env.backend_plugin(f"{PREFIX}.tasks:TASKS", f"{PREFIX}.tasks")
    borrower_plugin(BACKEND)
    service = TaskFileService(extra_paths=[])
    lent = {"LabRabi", "Lab_ramsey", "Lab_echo"}

    tasks = {task.name: task for task in service.list_task_info(MIRROR).tasks}

    assert set(tasks) == lent
    assert all(task.enabled for task in tasks.values())
    assert set(service.task_names(MIRROR)) == lent
    assert set(service.enabled_task_names(MIRROR)) == lent

    env.plugins_yaml(
        f"""
        backends:
          {MIRROR}:
            disabled_tasks: [Lab_echo]
        """
    )

    enabled = {task.name for task in service.list_task_info(MIRROR).tasks if task.enabled}
    assert enabled == {"LabRabi", "Lab_ramsey"}
    assert set(service.enabled_task_names(MIRROR)) == {"LabRabi", "Lab_ramsey"}


def test_inheritance_only_backend_with_a_task_list_borrows_the_listed_tasks(env: Env) -> None:
    env.module(f"{PREFIX}.tasks", GENERATED_TASKS)
    env.backend_plugin(f"{PREFIX}.tasks:TASKS", f"{PREFIX}.tasks")
    borrower_plugin(BACKEND)
    env.plugins_yaml(
        f"""
        backends:
          {MIRROR}:
            tasks:
              One Qubit: [LabRabi]
        """
    )

    tasks = TaskFileService(extra_paths=[]).list_task_info(MIRROR).tasks

    assert [(task.name, task.enabled) for task in tasks] == [("LabRabi", True)]


@pytest.mark.parametrize("backend", [MIRROR, "declared_unknown"])
def test_a_backend_without_own_or_inherited_tasks_is_not_found(env: Env, backend: str) -> None:
    borrower_plugin("declared_void")
    service = TaskFileService(extra_paths=[])

    with pytest.raises(HTTPException) as caught:
        service.list_task_info(backend)

    assert caught.value.status_code == 404
    assert service.enabled_task_names(backend) == []


def bundled_lender(tmp_path: Path, tasks: list[dict[str, object]]) -> None:
    """Register the lender backend with a bundled catalog listing ``tasks``."""
    catalog_path = tmp_path / "bundled_catalog.json"
    catalog_path.write_text(
        json.dumps({"version": 1, "backends": {BACKEND: tasks}}), encoding="utf-8"
    )
    register_plugin(
        PluginSpec(
            id="lab",
            name="Bundled lab",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name=BACKEND,
                    adapter=f"{PREFIX}.backend:Backend",
                    manifest=BackendManifest(
                        name=BACKEND,
                        bundled_task_module=f"{PREFIX}.bundled",
                        bundled_task_catalog_resolver=lambda: catalog_path,
                    ),
                ),
            ),
        )
    )


@pytest.mark.parametrize("listed", [False, True], ids=["opt-out", "task-list"])
def test_inheritance_only_backend_borrows_its_lenders_bundled_tasks(
    env: Env, tmp_path: Path, listed: bool
) -> None:
    bundled_lender(
        tmp_path,
        [
            {
                "name": "LabProbe",
                "class_name": "LabProbe",
                "task_type": "qubit",
                "description": "Probe.",
                "file_path": "p.py",
            }
        ],
    )
    borrower_plugin(BACKEND)
    if listed:
        env.plugins_yaml(
            f"""
            backends:
              {MIRROR}:
                tasks:
                  One Qubit: [LabProbe]
            """
        )
    service = TaskFileService(extra_paths=[])

    tasks = service.list_task_info(MIRROR).tasks

    assert [(task.name, task.enabled, task.description) for task in tasks] == [
        ("LabProbe", True, "Probe.")
    ]
    assert service.task_names(MIRROR) == ["LabProbe"]


def test_inheritance_only_backend_with_an_empty_bundled_lender_is_not_found(
    env: Env, tmp_path: Path
) -> None:
    bundled_lender(tmp_path, [])
    borrower_plugin(BACKEND)
    service = TaskFileService(extra_paths=[])

    for listing in (service.list_task_info, service.task_names):
        with pytest.raises(HTTPException) as caught:
            listing(MIRROR)
        assert caught.value.status_code == 404
    assert service.enabled_task_names(MIRROR) == []
