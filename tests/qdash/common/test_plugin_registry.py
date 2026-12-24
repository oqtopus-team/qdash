"""One ``PluginSpec`` feeds the backend, manifest, task, and scheduler registries."""

from __future__ import annotations

import importlib
import re
import sys
import textwrap
from importlib.metadata import EntryPoint, EntryPoints
from typing import TYPE_CHECKING

import pytest

from qdash.api.lib.backend_manifest import (
    clear_backend_manifest_cache,
    get_backend_manifest,
    list_registered_backend_manifests,
)
from qdash.api.lib.task_catalog import plugins as task_catalog_plugins
from qdash.api.lib.task_catalog.plugins import plugin_backends, plugin_task_sources
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.plugins import (
    PLUGIN_ENTRY_POINT_GROUP,
    PluginRegistrationError,
    clear_plugin_registry_cache,
    discover_plugins,
    get_plugin,
    iter_backend_specs,
    iter_hook_specs,
    iter_scheduler_specs,
    iter_task_specs,
    register_plugin,
    unregister_plugin,
)
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendManifest,
    BackendSpec,
    BaseTask,
    PluginCompatibilityError,
    PluginSpec,
    SchedulerSpec,
    TaskSpec,
)
from qdash.plugin_sdk.compatibility import parse_semver
from qdash.workflow.backends import registry as backend_registry
from qdash.workflow.backends.registry import (
    BackendRegistrationError,
    available_backends,
    build_backend,
)
from qdash.workflow.calibtasks import extensions, loader
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded
from qdash.workflow.engine.scheduler import registry as scheduler_registry
from qdash.workflow.engine.scheduler.registry import (
    SchedulerRegistrationError,
    available_scheduler_plugins,
    get_scheduler_plugin,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

PACKAGE = "qdash_test_unified_plugin"
# Contract versions this QDash cannot honor, relative to the installed SDK's version.
_MAJOR, _MINOR, _PATCH = parse_semver(PLUGIN_SDK_API_VERSION)
NEWER = f"{_MAJOR}.{_MINOR + 1}.0"
NEXT_MAJOR = f"{_MAJOR + 1}.0.0"
PLUGIN_REF = f"{PACKAGE}.plugin:PLUGIN"
BACKEND = "unified_lab"
SCHEDULER = "unified-lab-1q"

_SOURCES = {
    "__init__": "",
    "backend": """
        from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BaseBackend


        class UnifiedBackend(BaseBackend):
            name = "unified_lab"
            sdk_api_version = PLUGIN_SDK_API_VERSION

            def __init__(self, config):
                self.config = config

            def connect(self):
                pass

            def disconnect(self):
                pass

            @property
            def is_connected(self):
                return False

            def version(self):
                return "unified-1"

            def get_instance(self):
                return object()

            def prepare_for_execution(self, config, task_manager_id):
                pass
    """,
    "tasks": """
        from qdash.plugin_sdk import BaseTask, PostProcessResult, PreProcessResult, RunResult


        class UnifiedProbe(BaseTask):
            name = "UnifiedProbe"
            backend = "unified_lab"
            task_type = "qubit"

            def preprocess(self, backend, qid):
                return PreProcessResult(input_parameters={})

            def postprocess(self, backend, execution_id, run_result, qid):
                return PostProcessResult(output_parameters={})

            def run(self, backend, qid):
                return RunResult(raw_result=None)

            def batch_run(self, backend, qids):
                return RunResult(raw_result=None)
    """,
    "extra": """
        from qdash.plugin_sdk import BaseTask, PostProcessResult, PreProcessResult, RunResult


        class UnifiedExtra(BaseTask):
            name = "UnifiedExtra"
            backend = "unified_lab"
            task_type = "qubit"

            def preprocess(self, backend, qid):
                return PreProcessResult(input_parameters={})

            def postprocess(self, backend, execution_id, run_result, qid):
                return PostProcessResult(output_parameters={})

            def run(self, backend, qid):
                return RunResult(raw_result=None)

            def batch_run(self, backend, qids):
                return RunResult(raw_result=None)
    """,
    "scheduling": """
        class UnifiedScheduler:
            name = "unified-lab-1q"

            def plan(self, request):
                raise NotImplementedError
    """,
    "hooks": """
        def notify(event):
            return None
    """,
    "plugin": """
        from qdash.plugin_sdk import (
            BackendSpec,
            BackendManifest,
            PLUGIN_SDK_API_VERSION,
            HookSpec,
            PluginSpec,
            SchedulerSpec,
        )

        PLUGIN = PluginSpec(
            id="unified-lab",
            name="Unified Lab",
            version="0.1.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name="unified_lab",
                    adapter="qdash_test_unified_plugin.backend:UnifiedBackend",
                    manifest=BackendManifest(name="unified_lab", label="Unified Lab"),
                    task_modules=(
                        "qdash_test_unified_plugin.tasks",
                        "qdash_test_unified_plugin.tasks",
                    ),
                ),
            ),
            schedulers=(
                SchedulerSpec(
                    name="unified-lab-1q",
                    target="qdash_test_unified_plugin.scheduling:UnifiedScheduler",
                ),
            ),
            hooks=(
                HookSpec(
                    name="notify",
                    target="qdash_test_unified_plugin.hooks:notify",
                    events=("run.completed",),
                ),
            ),
        )


        NOT_A_SPEC = BackendManifest(name="unified_lab")


        def make_plugin():
            return PLUGIN
    """,
}


def _entry_point(name: str, value: str, group: str) -> EntryPoint:
    return EntryPoint(name=name, value=value, group=group)


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    """Write the test plugin package and isolate every registry; return an installer.

    The installer replaces the installed ``qdash.plugins`` entry points with the given ones.
    """
    root = tmp_path / "site-packages"
    package = root / PACKAGE
    package.mkdir(parents=True)
    for module, source in _SOURCES.items():
        (package / f"{module}.py").write_text(textwrap.dedent(source), encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    importlib.invalidate_caches()

    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", str(tmp_path / "extra"))
    monkeypatch.setattr(backend_registry, "_registered", {})
    monkeypatch.setattr(scheduler_registry, "_registered", {})
    monkeypatch.setattr(loader, "_loaded_backends", set())
    monkeypatch.setattr(extensions, "_failed_modules", set())
    snapshot = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}

    def install_entry_points(*installed: EntryPoint) -> None:
        def select(*, group: str, name: str | None = None) -> EntryPoints:
            found = EntryPoints(installed).select(group=group)
            return found if name is None else found.select(name=name)

        monkeypatch.setattr(plugin_registry, "entry_points", select)
        clear_plugin_registry_cache()
        clear_backend_manifest_cache()

    install_entry_points()
    yield install_entry_points
    clear_plugin_registry_cache()
    clear_backend_manifest_cache()
    clear_plugins_config_cache()
    BaseTask.registry.clear()
    BaseTask.registry.update(snapshot)
    for name in [name for name in sys.modules if name.split(".")[0] == PACKAGE]:
        del sys.modules[name]


def _plugin_spec() -> PluginSpec:
    module = importlib.import_module(f"{PACKAGE}.plugin")
    spec = module.PLUGIN
    assert isinstance(spec, PluginSpec)
    return spec


@pytest.fixture(params=["register_plugin", "entry_point", "entry_point_factory"])
def published(request: pytest.FixtureRequest, install: Callable[..., None]) -> PluginSpec:
    """Publish the test plugin through a registration, an entry point, or a factory."""
    if request.param == "register_plugin":
        spec = _plugin_spec()
        register_plugin(spec)
        return spec
    value = PLUGIN_REF if request.param == "entry_point" else f"{PACKAGE}.plugin:make_plugin"
    install(_entry_point("unified-lab", value, PLUGIN_ENTRY_POINT_GROUP))
    return _plugin_spec()


def test_discovery_lists_the_plugin_without_importing_its_targets(
    published: PluginSpec,
) -> None:
    assert discover_plugins() == (published,)
    assert get_plugin("unified-lab") is published
    assert get_plugin("missing") is None
    for module in ("backend", "tasks", "scheduling", "hooks"):
        assert f"{PACKAGE}.{module}" not in sys.modules


def test_backend_spec_resolves_in_the_worker(published: PluginSpec) -> None:
    assert iter_backend_specs() == ((published, published.backends[0]),)
    assert available_backends() == (BACKEND,)

    backend = build_backend(BACKEND, {"chip_id": "64Q"})

    assert type(backend).__name__ == "UnifiedBackend"
    assert vars(backend)["config"] == {"chip_id": "64Q"}


def test_backend_manifest_resolves_in_the_api(published: PluginSpec) -> None:
    manifest = published.backends[0].manifest

    assert get_backend_manifest(BACKEND) is manifest
    assert list_registered_backend_manifests() == {BACKEND: manifest}


def test_task_modules_load_once_as_the_backend_own_tasks(published: PluginSpec) -> None:
    own, others = loader._plugin_task_modules(BACKEND)
    assert [item.module for item in own] == [f"{PACKAGE}.tasks"]
    assert others == []

    ensure_backend_tasks_loaded(BACKEND)

    assert list(BaseTask.registry[BACKEND]) == ["UnifiedProbe"]


def test_task_catalog_finds_the_task_module_sources(published: PluginSpec) -> None:
    sources = plugin_task_sources(BACKEND)

    assert [(source.module, source.is_package) for source in sources] == [
        (f"{PACKAGE}.tasks", False)
    ]
    assert sources[0].module_file == "tasks.py"
    assert BACKEND in plugin_backends()


def test_scheduler_spec_resolves(published: PluginSpec) -> None:
    assert iter_scheduler_specs() == ((published, published.schedulers[0]),)
    assert available_scheduler_plugins()[-1] == SCHEDULER

    plugin = get_scheduler_plugin(SCHEDULER)

    assert type(plugin).__name__ == "UnifiedScheduler"


def test_hook_spec_is_listed(published: PluginSpec) -> None:
    assert iter_hook_specs() == ((published, published.hooks[0]),)
    assert published.hooks[0].events == ("run.completed",)


@pytest.mark.usefixtures("install")
def test_a_scheduler_spec_cannot_claim_a_built_in_name() -> None:
    register_plugin(
        PluginSpec(
            id="greedy",
            name="Greedy",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            schedulers=(SchedulerSpec(name="resource-conflict-1q", target="a.b:C"),),
        )
    )

    with pytest.raises(SchedulerRegistrationError, match="is built in"):
        available_scheduler_plugins()


@pytest.mark.usefixtures("install")
def test_two_plugins_claiming_one_backend_fail() -> None:
    register_plugin(_plugin_spec())
    register_plugin(
        PluginSpec(
            id="copycat",
            name="Copycat",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(name=BACKEND, adapter="a.b:C", manifest=BackendManifest(name=BACKEND)),
            ),
        )
    )

    with pytest.raises(BackendRegistrationError, match="plugin 'copycat'"):
        available_backends()
    with pytest.raises(ValueError, match="plugin 'unified-lab'"):
        get_backend_manifest(BACKEND)


@pytest.mark.usefixtures("install")
def test_an_incompatible_plugin_cannot_be_registered() -> None:
    spec = PluginSpec(id="future", name="Future", version="9", sdk_api_version=NEXT_MAJOR)

    with pytest.raises(PluginCompatibilityError, match="'future'"):
        register_plugin(spec)
    assert discover_plugins() == ()


def test_an_incompatible_entry_point_fails_discovery(
    install: Callable[..., None], tmp_path: Path
) -> None:
    (tmp_path / "site-packages" / PACKAGE / "future.py").write_text(
        textwrap.dedent(
            f"""
            from qdash.plugin_sdk import PluginSpec

            PLUGIN = PluginSpec(id="future", name="Future", version="9", sdk_api_version="{NEWER}")
            """
        ),
        encoding="utf-8",
    )
    install(_entry_point("future", f"{PACKAGE}.future:PLUGIN", PLUGIN_ENTRY_POINT_GROUP))

    with pytest.raises(PluginCompatibilityError, match=re.escape(NEWER)):
        discover_plugins()
    # The subsystem registries skip the broken plugin instead of failing.
    assert available_backends() == ()


def test_a_broken_plugin_leaves_the_healthy_ones_usable(
    install: Callable[..., None], caplog: pytest.LogCaptureFixture
) -> None:
    install(
        _entry_point("unified-lab", PLUGIN_REF, PLUGIN_ENTRY_POINT_GROUP),
        _entry_point("broken", "missing_package.plugin:P", PLUGIN_ENTRY_POINT_GROUP),
    )
    register_plugin(_extension_spec(f"{PACKAGE}.extra"))

    with caplog.at_level("WARNING", logger=plugin_registry.__name__):
        assert available_backends() == (BACKEND,)
        assert available_scheduler_plugins()[-1] == SCHEDULER
        assert [spec.id for spec, _ in iter_task_specs()] == ["unified-extra"]
        assert [spec.id for spec, _ in iter_hook_specs()] == ["unified-lab"]
        assert get_backend_manifest(BACKEND) is _plugin_spec().backends[0].manifest

    assert [source.module for source in plugin_task_sources(BACKEND)] == [
        f"{PACKAGE}.tasks",
        f"{PACKAGE}.extra",
    ]
    assert BACKEND in plugin_backends()
    warnings = [r.getMessage() for r in caplog.records if "Skipping plugin" in r.getMessage()]
    assert len(warnings) == 1
    assert "'broken'" in warnings[0]
    with pytest.raises(ImportError, match="could not be loaded"):
        discover_plugins()


@pytest.mark.usefixtures("install")
def test_an_incompatible_plugin_manifest_fails_the_manifest_lookup() -> None:
    register_plugin(
        PluginSpec(
            id="mixed",
            name="Mixed",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name="mixed_lab",
                    adapter="a.b:C",
                    manifest=BackendManifest(name="mixed_lab", sdk_api_version=NEWER),
                ),
            ),
        )
    )

    with pytest.raises(PluginCompatibilityError, match="mixed_lab"):
        get_backend_manifest("mixed_lab")


def test_an_entry_point_must_be_named_after_the_plugin_id(
    install: Callable[..., None],
) -> None:
    install(_entry_point("other-id", PLUGIN_REF, PLUGIN_ENTRY_POINT_GROUP))

    with pytest.raises(PluginRegistrationError, match="has id 'unified-lab'"):
        discover_plugins()


def test_two_entry_points_cannot_claim_one_id(install: Callable[..., None]) -> None:
    install(
        _entry_point("unified-lab", PLUGIN_REF, PLUGIN_ENTRY_POINT_GROUP),
        _entry_point("unified-lab", f"{PACKAGE}.plugin:make_plugin", PLUGIN_ENTRY_POINT_GROUP),
    )

    with pytest.raises(PluginRegistrationError, match="claimed by several entry points"):
        discover_plugins()


def test_an_entry_point_must_publish_a_plugin_spec(install: Callable[..., None]) -> None:
    install(_entry_point("unified-lab", f"{PACKAGE}.plugin:NOT_A_SPEC", PLUGIN_ENTRY_POINT_GROUP))

    with pytest.raises(TypeError, match="not a PluginSpec"):
        discover_plugins()


def test_an_unimportable_entry_point_raises_import_error(install: Callable[..., None]) -> None:
    install(_entry_point("unified-lab", "missing_package.plugin:P", PLUGIN_ENTRY_POINT_GROUP))

    with pytest.raises(ImportError, match="could not be loaded"):
        discover_plugins()


def test_a_registration_replaces_an_entry_point_and_can_be_removed(
    install: Callable[..., None],
) -> None:
    install(_entry_point("unified-lab", PLUGIN_REF, PLUGIN_ENTRY_POINT_GROUP))
    replacement = PluginSpec(
        id="unified-lab", name="Replacement", version="2", sdk_api_version=PLUGIN_SDK_API_VERSION
    )

    register_plugin(replacement)
    assert discover_plugins() == (replacement,)
    assert available_backends() == ()
    with pytest.raises(PluginRegistrationError, match="already registered"):
        register_plugin(replacement)
    register_plugin(replacement, overwrite=True)

    unregister_plugin("unified-lab")
    assert discover_plugins() == (_plugin_spec(),)
    assert available_backends() == (BACKEND,)


@pytest.mark.usefixtures("install")
def test_register_plugin_rejects_other_types() -> None:
    with pytest.raises(TypeError, match="Expected PluginSpec"):
        register_plugin({"id": "x"})  # ty: ignore[invalid-argument-type]


@pytest.mark.usefixtures("install")
def test_a_task_catalog_skips_a_broken_plugin(caplog: pytest.LogCaptureFixture) -> None:
    def broken() -> tuple[object, ...]:
        raise ImportError("broken plugin")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(task_catalog_plugins, "iter_backend_specs", broken)
        assert plugin_task_sources(BACKEND) == []
    assert "Cannot load qdash.plugins plugins" in caplog.text


def test_a_registration_masks_a_broken_entry_point(install: Callable[..., None]) -> None:
    install(_entry_point("unified-lab", "missing_package.plugin:P", PLUGIN_ENTRY_POINT_GROUP))
    spec = _plugin_spec()

    register_plugin(spec)

    assert get_plugin("unified-lab") is spec
    assert discover_plugins() == (spec,)
    assert available_backends() == (BACKEND,)


_OVERRIDE_TASK = """
from qdash.plugin_sdk import BaseTask, PostProcessResult, PreProcessResult, RunResult


class UnifiedProbe(BaseTask):
    name = "UnifiedProbe"
    backend = "unified_lab"
    task_type = "qubit"
    overridden = True

    def preprocess(self, backend, qid):
        return PreProcessResult(input_parameters={})

    def postprocess(self, backend, execution_id, run_result, qid):
        return PostProcessResult(output_parameters={})

    def run(self, backend, qid):
        return RunResult(raw_result=None)

    def batch_run(self, backend, qids):
        return RunResult(raw_result=None)
"""


def _extension_spec(*modules: str) -> PluginSpec:
    return PluginSpec(
        id="unified-extra",
        name="Unified Extra",
        version="1",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        tasks=(TaskSpec(backend=BACKEND, modules=modules),),
    )


@pytest.fixture
def overridden_tasks(install: Callable[..., None], tmp_path: Path) -> PluginSpec:
    """Publish the plugin, a second plugin contributing tasks to its backend, and a
    ``plugins.yaml`` task module overriding the plugin's own task."""
    (tmp_path / "site-packages" / PACKAGE / "override.py").write_text(
        _OVERRIDE_TASK, encoding="utf-8"
    )
    (tmp_path / "config" / "app" / "plugins.yaml").write_text(
        textwrap.dedent(
            f"""
            backends:
              {BACKEND}:
                task_modules:
                  - {PACKAGE}.override
            """
        ),
        encoding="utf-8",
    )
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    install(_entry_point("unified-lab", PLUGIN_REF, PLUGIN_ENTRY_POINT_GROUP))
    # The own task module repeated here loads once, as the backend's own.
    extension = _extension_spec(f"{PACKAGE}.extra", f"{PACKAGE}.tasks")
    register_plugin(extension)
    return extension


def test_task_specs_are_listed(overridden_tasks: PluginSpec) -> None:
    assert iter_task_specs() == ((overridden_tasks, overridden_tasks.tasks[0]),)


@pytest.mark.usefixtures("overridden_tasks")
def test_task_spec_modules_load_after_plugins_yaml_without_repeating_own_modules() -> None:
    own, others = loader._plugin_task_modules(BACKEND)
    assert [item.module for item in own] == [f"{PACKAGE}.tasks"]
    assert [item.module for item in others] == [f"{PACKAGE}.extra"]

    ensure_backend_tasks_loaded(BACKEND)

    tasks = BaseTask.registry[BACKEND]
    assert tasks["UnifiedProbe"].__module__ == f"{PACKAGE}.override"
    assert tasks["UnifiedExtra"].__module__ == f"{PACKAGE}.extra"


@pytest.mark.usefixtures("overridden_tasks")
def test_the_task_catalog_lists_own_then_plugins_yaml_then_task_spec_modules() -> None:
    sources = plugin_task_sources(BACKEND)

    assert [(source.module, source.source) for source in sources] == [
        (f"{PACKAGE}.tasks", task_catalog_plugins.PLUGIN_TASK_MODULE_SOURCE),
        (f"{PACKAGE}.override", task_catalog_plugins.TASK_MODULE_SOURCE),
        (f"{PACKAGE}.extra", task_catalog_plugins.TASK_SPEC_SOURCE),
    ]


@pytest.mark.usefixtures("install")
def test_a_task_spec_alone_lists_its_backend_in_the_catalog() -> None:
    register_plugin(_extension_spec(f"{PACKAGE}.extra"))

    assert BACKEND in plugin_backends()
    assert [source.module for source in plugin_task_sources(BACKEND)] == [f"{PACKAGE}.extra"]
