"""Plugin task module sources are located without importing the plugin or its parents."""

from __future__ import annotations

import importlib
import logging
import sys
import textwrap
from importlib.metadata import EntryPoint, EntryPoints
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.api.lib.task_catalog import discover_tasks, plugins
from qdash.api.lib.task_catalog.plugins import (
    PLUGIN_TASK_MODULE_SOURCE,
    TASK_MODULE_SOURCE,
    TASK_SPEC_SOURCE,
    PluginTaskSource,
    bundled_task_directories,
    bundled_task_modules,
    plugin_backends,
    plugin_task_sources,
    resolve_module_source,
)
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendManifest,
    BackendSpec,
    PluginSpec,
    TaskSpec,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

PREFIX = "qdash_catalog_plugin_probe"


class PluginEnv:
    """A private ``plugins.yaml``, import root, and plugin list for one test."""

    def __init__(self, root: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.config_dir = config_dir
        self._monkeypatch = monkeypatch

    def write(self, relative: str, source: str = "") -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        importlib.invalidate_caches()
        return path

    def plugins_yaml(self, content: str) -> None:
        (self.config_dir / "plugins.yaml").write_text(textwrap.dedent(content), encoding="utf-8")
        clear_cache()

    def backend_plugin(self, backend: str, *task_modules: str) -> None:
        """Register a plugin contributing ``backend`` with its own ``task_modules``."""
        backend_spec = BackendSpec(
            name=backend, adapter=f"{PREFIX}.backend:Backend", task_modules=task_modules
        )
        self._register(f"{backend}-backend", backends=(backend_spec,))

    def task_plugin(self, backend: str, *modules: str) -> None:
        """Register a plugin adding ``modules`` to the tasks of ``backend``."""
        task_spec = TaskSpec(backend=backend, modules=modules)
        self._register(f"{backend}-extra", tasks=(task_spec,))

    @staticmethod
    def _register(
        plugin_id: str,
        *,
        backends: tuple[BackendSpec, ...] = (),
        tasks: tuple[TaskSpec, ...] = (),
    ) -> None:
        register_plugin(
            PluginSpec(
                id=plugin_id.replace("_", "-"),
                name=plugin_id,
                version="1",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                backends=backends,
                tasks=tasks,
            )
        )

    def manifests(self, *manifests: BackendManifest) -> None:
        self._monkeypatch.setattr(
            plugins,
            "list_registered_backend_manifests",
            lambda: {manifest.name: manifest for manifest in manifests},
        )


@pytest.fixture
def plugin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PluginEnv]:
    config_dir = tmp_path / "config"
    root = tmp_path / "site-packages"
    (config_dir / "app").mkdir(parents=True)
    root.mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    monkeypatch.setattr(plugins, "list_registered_backend_manifests", dict)
    clear_plugin_registry_cache()
    clear_cache()
    yield PluginEnv(root, config_dir / "app", monkeypatch)
    clear_plugin_registry_cache()
    clear_cache()


def test_package_resolves_to_its_directory(plugin_env: PluginEnv) -> None:
    plugin_env.write(f"{PREFIX}/__init__.py")
    plugin_env.write(f"{PREFIX}/tasks/__init__.py")

    assert resolve_module_source(f"{PREFIX}.tasks") == [(plugin_env.root / PREFIX / "tasks", None)]
    assert resolve_module_source(PREFIX) == [(plugin_env.root / PREFIX, None)]


def test_module_resolves_to_its_file(plugin_env: PluginEnv) -> None:
    plugin_env.write(f"{PREFIX}/__init__.py")
    plugin_env.write(f"{PREFIX}/tasks.py")
    plugin_env.write(f"{PREFIX}_single.py")

    assert resolve_module_source(f"{PREFIX}.tasks") == [(plugin_env.root / PREFIX, "tasks.py")]
    assert resolve_module_source(f"{PREFIX}_single") == [(plugin_env.root, f"{PREFIX}_single.py")]


def test_regular_package_wins_over_a_module_of_the_same_name(plugin_env: PluginEnv) -> None:
    plugin_env.write(f"{PREFIX}/__init__.py")
    plugin_env.write(f"{PREFIX}/tasks.py")
    plugin_env.write(f"{PREFIX}/tasks/__init__.py")

    assert resolve_module_source(f"{PREFIX}.tasks") == [(plugin_env.root / PREFIX / "tasks", None)]


def test_namespace_package_resolves_to_its_directory(plugin_env: PluginEnv) -> None:
    plugin_env.write(f"{PREFIX}_ns/lab/tasks.py")

    assert resolve_module_source(f"{PREFIX}_ns.lab") == [
        (plugin_env.root / f"{PREFIX}_ns" / "lab", None)
    ]


def test_resolution_runs_no_plugin_or_parent_package_code(plugin_env: PluginEnv) -> None:
    failing = "import qibo\nraise RuntimeError('plugin code must not run')\n"
    plugin_env.write(f"{PREFIX}/__init__.py", failing)
    plugin_env.write(f"{PREFIX}/tasks/__init__.py", failing)
    plugin_env.write(f"{PREFIX}/tasks/probe.py", failing + "class Probe:\n    name = 'Probe'\n")

    [(directory, module_file)] = resolve_module_source(f"{PREFIX}.tasks")
    tasks = discover_tasks(directory, directory).tasks

    assert module_file is None
    assert [task.name for task in tasks] == ["Probe"]
    assert not [name for name in sys.modules if name.startswith(PREFIX)]
    assert "qibo" not in sys.modules


@pytest.mark.parametrize(
    "module",
    [f"{PREFIX}_missing", f"{PREFIX}.missing", f"{PREFIX}.plain.child", "sys", "math"],
)
def test_module_without_a_python_source_does_not_resolve(
    plugin_env: PluginEnv, module: str
) -> None:
    plugin_env.write(f"{PREFIX}/__init__.py")
    plugin_env.write(f"{PREFIX}/plain.py")

    assert resolve_module_source(module) == []


def test_sources_follow_own_modules_then_task_modules_then_task_specs(
    plugin_env: PluginEnv,
) -> None:
    plugin_env.write(f"{PREFIX}/__init__.py")
    plugin_env.write(f"{PREFIX}/own.py")
    plugin_env.write(f"{PREFIX}/configured.py")
    plugin_env.write(f"{PREFIX}/entry/__init__.py")
    plugin_env.plugins_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {PREFIX}.configured
        """
    )
    plugin_env.backend_plugin("lab", f"{PREFIX}.own", f"{PREFIX}.own")
    # The own module repeated by another plugin is listed once, as the backend's own.
    plugin_env.task_plugin("lab", f"{PREFIX}.entry", f"{PREFIX}.own")
    plugin_env.task_plugin("other", f"{PREFIX}.configured")

    assert plugin_task_sources("lab") == [
        PluginTaskSource(
            "lab", f"{PREFIX}.own", PLUGIN_TASK_MODULE_SOURCE, plugin_env.root / PREFIX, "own.py"
        ),
        PluginTaskSource(
            "lab",
            f"{PREFIX}.configured",
            TASK_MODULE_SOURCE,
            plugin_env.root / PREFIX,
            "configured.py",
        ),
        PluginTaskSource(
            "lab", f"{PREFIX}.entry", TASK_SPEC_SOURCE, plugin_env.root / PREFIX / "entry"
        ),
    ]
    assert plugin_backends() == {"lab", "other"}


def test_invalid_and_missing_sources_are_skipped_with_a_warning(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    plugin_env.write(f"{PREFIX}_ok.py")
    plugin_env.plugins_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - not a module
              - {PREFIX}_absent
              - {PREFIX}_ok
          broken:
            task_modules:
              - {PREFIX}_absent
        """
    )
    plugin_env.task_plugin("lab", f"{PREFIX}_gone")

    with caplog.at_level(logging.WARNING, logger=plugins.__name__):
        sources = plugin_task_sources("lab")

    assert [source.module for source in sources] == [f"{PREFIX}_ok"]
    messages = caplog.text
    assert "not a module" in messages
    assert f"{PREFIX}_absent" in messages
    assert f"{PREFIX}_gone" in messages
    assert plugin_backends() == {"lab"}


def test_a_broken_plugin_is_skipped_without_failing_discovery(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    plugin_env.write(f"{PREFIX}_ok.py")
    plugin_env.plugins_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {PREFIX}_ok
        """
    )

    def broken() -> tuple[object, ...]:
        raise ImportError("broken plugin")

    monkeypatch.setattr(plugins, "iter_task_specs", broken)

    with caplog.at_level(logging.WARNING, logger=plugins.__name__):
        backends = plugin_backends()
        sources = plugin_task_sources("lab")

    assert backends == {"lab"}
    assert [source.module for source in sources] == [f"{PREFIX}_ok"]
    assert "Cannot load qdash.plugins plugins" in caplog.text


def test_a_broken_entry_point_keeps_a_healthy_task_plugin(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    plugin_env.write(f"{PREFIX}_ok.py")
    broken = EntryPoint(name="broken", value="missing_package.plugin:P", group="qdash.plugins")
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints((broken,)))
    clear_plugin_registry_cache()
    plugin_env.task_plugin("lab", f"{PREFIX}_ok")

    with caplog.at_level(logging.WARNING):
        sources = plugin_task_sources("lab")

    assert [(source.module, source.source) for source in sources] == [
        (f"{PREFIX}_ok", TASK_SPEC_SOURCE)
    ]
    assert plugin_backends() == {"lab"}
    assert "Skipping plugin 'broken'" in caplog.text


def test_tasks_declared_with_the_plugin_sdk_are_read_statically(plugin_env: PluginEnv) -> None:
    plugin_env.write(f"{PREFIX}/__init__.py")
    plugin_env.write(
        f"{PREFIX}/params.py",
        """
        from qdash.plugin_sdk import ParameterDef, Unit

        qubit_frequency = ParameterDef(
            name="qubit_frequency", unit=Unit.GHz, description="Qubit bare frequency"
        )
        t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")
        """,
    )
    plugin_env.write(f"{PREFIX}/tasks/__init__.py")
    plugin_env.write(
        f"{PREFIX}/tasks/check_t1.py",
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


        class CheckT1(BaseTask):
            name = "CheckT1"
            backend = "lab"
            task_type = "qubit"
            documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
                description="Measure T1."
            )
            input_spec = inputs(params.qubit_frequency)
            output_spec = outputs(params.t1)
            run_spec = {{
                "shots": RunParameterSpec(unit=Unit.none, value_type="int", default=1024),
            }}
        """,
    )

    [(directory, _)] = resolve_module_source(f"{PREFIX}.tasks")
    [task] = discover_tasks(directory, directory).tasks

    assert task.name == "CheckT1"
    assert task.task_type == "qubit"
    assert task.description == "Measure T1."
    assert task.input_parameters["qubit_frequency"]["unit"] == "GHz"
    assert task.input_parameters["qubit_frequency"]["resolution"] == "database_required"
    assert task.output_parameters == ["t1"]
    assert task.run_parameters["shots"]["value"] == 1024
    assert not [name for name in sys.modules if name.startswith(PREFIX)]


def _bundled(name: str, module: str) -> BackendManifest:
    """A manifest whose plugin ships a catalog of the task package ``module``."""
    return BackendManifest(
        name=name,
        bundled_task_module=module,
        bundled_task_catalog_resolver=lambda: Path(f"/catalogs/{name}.json"),
    )


def test_bundled_task_modules_come_from_backend_manifests(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    plugin_env.write(f"{PREFIX}/__init__.py")
    plugin_env.write(f"{PREFIX}/tasks/__init__.py")
    plugin_env.manifests(
        _bundled("lab", f"{PREFIX}.tasks"),
        _bundled("missing_lab", f"{PREFIX}_missing.tasks"),
        _bundled("broken_lab", "not a module"),
        BackendManifest(name="external_lab"),
    )

    with caplog.at_level(logging.WARNING):
        modules = bundled_task_modules()

    assert modules == {"lab": f"{PREFIX}.tasks", "missing_lab": f"{PREFIX}_missing.tasks"}
    assert "'broken_lab' bundled task module 'not a module'" in caplog.text
    assert bundled_task_directories() == {"lab": plugin_env.root / PREFIX / "tasks"}


def test_non_string_bundled_task_module_is_skipped(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture
) -> None:
    plugin_env.manifests(
        BackendManifest(
            name="int_lab",
            bundled_task_module=123,  # ty: ignore[invalid-argument-type]
            bundled_task_catalog_resolver=lambda: Path("/catalogs/int_lab.json"),
        )
    )

    with caplog.at_level(logging.WARNING):
        assert bundled_task_modules() == {}

    assert "'int_lab' bundled task module 123" in caplog.text


def test_without_manifests_nothing_is_bundled(plugin_env: PluginEnv) -> None:
    assert bundled_task_modules() == {}
    assert bundled_task_directories() == {}


def test_unloadable_manifests_bundle_nothing(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail() -> dict[str, BackendManifest]:
        raise ImportError("broken manifest entry point")

    monkeypatch.setattr(plugins, "list_registered_backend_manifests", fail)

    with caplog.at_level(logging.WARNING):
        assert bundled_task_modules() == {}

    assert "Cannot load backend manifests" in caplog.text


def test_bundled_task_module_is_not_parsed_again(plugin_env: PluginEnv) -> None:
    plugin_env.write(f"{PREFIX}/__init__.py")
    plugin_env.write(f"{PREFIX}/tasks/__init__.py")
    plugin_env.write(f"{PREFIX}/extra.py")
    plugin_env.backend_plugin("lab", f"{PREFIX}.tasks")
    plugin_env.task_plugin("lab", f"{PREFIX}.extra")

    assert [source.module for source in plugin_task_sources("lab")] == [
        f"{PREFIX}.tasks",
        f"{PREFIX}.extra",
    ]

    plugin_env.manifests(_bundled("lab", f"{PREFIX}.tasks"))

    assert [source.module for source in plugin_task_sources("lab")] == [f"{PREFIX}.extra"]
