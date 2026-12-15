"""A custom backend runs its tasks without importing qubex."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import textwrap
import threading
import types
from importlib.metadata import EntryPoints
from importlib.metadata import entry_points as installed_entry_points
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendManifest,
    BackendSpec,
    BaseTask,
    PluginSpec,
    ServicesUnavailableError,
    TaskSpec,
    get_services,
)
from qdash.plugin_sdk.runtime import clear_services, install_services
from qdash.repository.plugin_services import ServerServices
from qdash.workflow.calibtasks import ensure_backend_tasks_loaded, extensions, loader
from qdash.workflow.calibtasks.extensions import EXTENSION_PACKAGE_PREFIX

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

REPO_ROOT = Path(__file__).resolve().parents[4]

_CUSTOM_TASK = textwrap.dedent(
    """
    from qdash.plugin_sdk import BaseTask, PostProcessResult, PreProcessResult, RunResult


    class LabProbe(BaseTask):
        \"\"\"A task for a lab-owned backend.\"\"\"

        name = "LabProbe"
        backend = "custom_backend"
        task_type = "qubit"

        def preprocess(self, backend, qid):
            return PreProcessResult(input_parameters={})

        def postprocess(self, backend, execution_id, run_result, qid):
            return PostProcessResult(output_parameters={})

        def run(self, backend, qid):
            return RunResult(raw_result=None)

        def batch_run(self, backend, qids):
            return RunResult(raw_result=None)
    """
)

# A None entry in sys.modules makes every later `import qubex` raise ImportError.
_SCRIPT = textwrap.dedent(
    """
    import json
    import sys

    sys.modules["qubex"] = None
    sys.modules["qxcore"] = None

    import qdash.workflow.calibtasks.raw_data
    from qdash.workflow.calibtasks import ensure_backend_tasks_loaded, generate_task_instances
    from qdash.workflow.calibtasks.active_protocols import is_mux_task

    ensure_backend_tasks_loaded("custom_backend")
    instances = generate_task_instances(["LabProbe"], {"LabProbe": {}}, "custom_backend")
    print(json.dumps({
        "task": type(instances["LabProbe"]).__name__,
        "mux": is_mux_task("LabProbe", "custom_backend"),
        "loaded": sorted(
            name for name in sys.modules
            if name.startswith(("qdash_qubex.tasks", "qdash_qubex_emulator.tasks"))
        ),
    }))
    """
)


def test_custom_backend_tasks_load_without_qubex(tmp_path: Path) -> None:
    task_file = tmp_path / "custom_backend" / "lab_probe.py"
    task_file.parent.mkdir(parents=True)
    task_file.write_text(_CUSTOM_TASK)
    # A qubex directory in the same root must not load for another backend.
    qubex_file = tmp_path / "qubex" / "needs_qubex.py"
    qubex_file.parent.mkdir(parents=True)
    qubex_file.write_text("import qubex\n")
    env = {**os.environ, "CALIB_TASKS_EXTRA_PATHS": str(tmp_path)}

    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _SCRIPT],
        capture_output=True,
        check=False,
        cwd=REPO_ROOT,
        env=env,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "needs_qubex" not in result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {
        "task": "LabProbe",
        "mux": False,
        "loaded": [],
    }


_GATE_MODULE = "_qdash_test_loader_gate"
# Long enough that a thread the lock does not hold back finishes well within it.
_BLOCKED_JOIN_SECONDS = 0.5


def _gated_task(task_name: str, backend: str, *, fail: bool = False) -> str:
    """Return a task module that pauses its import until the test opens the gate."""
    tail = "raise RuntimeError('broken custom task')\n" if fail else ""
    return (
        textwrap.dedent(
            f"""
            from {_GATE_MODULE} import entered, release
            from qdash.plugin_sdk import BaseTask


            class {task_name}(BaseTask):
                name = "{task_name}"
                backend = "{backend}"
                task_type = "qubit"


            entered.set()
            assert release.wait(10), "the test never opened the gate"
            """
        )
        + tail
    )


@pytest.fixture
def gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[types.SimpleNamespace]:
    """Share import-pausing events with custom task modules and restore loader state."""
    namespace = types.SimpleNamespace(entered=threading.Event(), release=threading.Event())
    module = types.ModuleType(_GATE_MODULE)
    vars(module).update(entered=namespace.entered, release=namespace.release)
    snapshot = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    monkeypatch.setitem(sys.modules, _GATE_MODULE, module)
    monkeypatch.setattr(loader, "_loaded_backends", set())
    monkeypatch.setattr(extensions, "_failed_modules", set())
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", str(tmp_path))
    yield namespace
    namespace.release.set()
    BaseTask.registry.clear()
    BaseTask.registry.update(snapshot)
    for name in [name for name in sys.modules if name.startswith(EXTENSION_PACKAGE_PREFIX)]:
        del sys.modules[name]


def _start(target: Callable[..., object], *args: object) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def test_concurrent_first_load_waits_for_the_registration(
    tmp_path: Path, gate: types.SimpleNamespace
) -> None:
    task_file = tmp_path / "custom_backend" / "slow.py"
    task_file.parent.mkdir(parents=True)
    task_file.write_text(_gated_task("SlowProbe", "custom_backend"))
    seen: list[bool] = []

    def second_caller() -> None:
        ensure_backend_tasks_loaded("custom_backend")
        seen.append("SlowProbe" in BaseTask.registry.get("custom_backend", {}))

    first = _start(ensure_backend_tasks_loaded, "custom_backend")
    assert gate.entered.wait(10)
    second = _start(second_caller)
    second.join(_BLOCKED_JOIN_SECONDS)

    assert second.is_alive(), "the second caller returned while the first was still importing"
    gate.release.set()
    first.join(10)
    second.join(10)
    assert seen == [True]


def test_failed_load_of_one_backend_keeps_another_backends_tasks(
    tmp_path: Path, gate: types.SimpleNamespace
) -> None:
    broken = tmp_path / "backend_b" / "broken.py"
    broken.parent.mkdir(parents=True)
    broken.write_text(_gated_task("BrokenProbe", "backend_b", fail=True))
    healthy = tmp_path / "backend_a" / "healthy.py"
    healthy.parent.mkdir(parents=True)
    healthy.write_text(
        textwrap.dedent(
            """
            from qdash.plugin_sdk import BaseTask


            class HealthyProbe(BaseTask):
                name = "HealthyProbe"
                backend = "backend_a"
                task_type = "qubit"
            """
        )
    )

    failing = _start(ensure_backend_tasks_loaded, "backend_b")
    assert gate.entered.wait(10)
    succeeding = _start(ensure_backend_tasks_loaded, "backend_a")
    succeeding.join(_BLOCKED_JOIN_SECONDS)

    assert succeeding.is_alive(), "backend_a loaded while backend_b's import could still roll back"
    gate.release.set()
    failing.join(10)
    succeeding.join(10)
    assert "HealthyProbe" in BaseTask.registry.get("backend_a", {})
    assert "BrokenProbe" not in BaseTask.registry.get("backend_b", {})


_PLUGIN_PREFIX = "_qdash_test_plugin"


def _task_source(class_name: str, task_name: str, backend: str, origin: str) -> str:
    return textwrap.dedent(
        f"""
        from qdash.plugin_sdk import BaseTask


        class {class_name}(BaseTask):
            name = "{task_name}"
            backend = "{backend}"
            task_type = "qubit"
            origin = "{origin}"
        """
    )


@pytest.fixture
def plugin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[types.SimpleNamespace]:
    """Give a test its own ``plugins.yaml``, plugin import root, and loader state."""
    from qdash.common.config.loader import ConfigLoader
    from qdash.common.config.plugins import clear_cache

    config_dir = tmp_path / "config"
    plugin_root = tmp_path / "site-packages"
    extra_root = tmp_path / "extra"
    for directory in (config_dir / "app", plugin_root, extra_root):
        directory.mkdir(parents=True)
    # Built-in tasks register only on first import, so import them before the snapshot that
    # teardown restores; otherwise later tests in this process would find them missing.
    for package in ("qdash_qubex.tasks", "qdash_qubex_emulator.tasks"):
        importlib.import_module(package)
    snapshot = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(loader, "_loaded_backends", set())
    monkeypatch.setattr(extensions, "_failed_modules", set())
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", str(extra_root))
    monkeypatch.syspath_prepend(str(plugin_root))
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    clear_cache()

    def write_backend_yaml(content: str) -> None:
        (config_dir / "app" / "plugins.yaml").write_text(textwrap.dedent(content))
        clear_cache()

    def write_module(dotted: str, source: str) -> None:
        path = plugin_root.joinpath(*dotted.split(".")).with_suffix(".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        for parent in path.parent.relative_to(plugin_root).parents:
            (plugin_root / parent / "__init__.py").touch()
        (path.parent / "__init__.py").touch()
        path.write_text(source)

    yield types.SimpleNamespace(
        write_backend_yaml=write_backend_yaml,
        write_module=write_module,
        extra_root=extra_root,
        plugin_root=plugin_root,
    )
    clear_cache()
    clear_plugin_registry_cache()
    BaseTask.registry.clear()
    BaseTask.registry.update(snapshot)
    for name in [
        name for name in sys.modules if name.startswith((_PLUGIN_PREFIX, EXTENSION_PACKAGE_PREFIX))
    ]:
        del sys.modules[name]


def _add_tasks(plugin_id: str, backend: str, *modules: str) -> None:
    """Register a plugin adding ``modules`` to the tasks of ``backend``."""
    register_plugin(
        PluginSpec(
            id=plugin_id,
            name=plugin_id,
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            tasks=(TaskSpec(backend=backend, modules=modules),),
        )
    )


def _use_installed_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin_registry, "entry_points", installed_entry_points)
    clear_plugin_registry_cache()


def _origin(backend: str, task_name: str) -> str:
    return str(vars(BaseTask.registry[backend][task_name])["origin"])


def test_task_modules_register_the_backend_tasks(plugin_env: types.SimpleNamespace) -> None:
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.tasks", _task_source("LabProbe", "LabProbe", "lab", "module")
    )
    plugin_env.write_backend_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {_PLUGIN_PREFIX}.tasks
        """
    )

    ensure_backend_tasks_loaded("lab")

    assert _origin("lab", "LabProbe") == "module"
    assert "lab" in loader._loaded_backends


@pytest.fixture
def no_services() -> Iterator[None]:
    """Start a test with no server services installed, as a fresh process does."""
    try:
        previous = get_services()
    except ServicesUnavailableError:
        previous = None
    clear_services()
    yield
    if previous is None:
        clear_services()
    else:
        install_services(previous)


@pytest.mark.usefixtures("no_services")
def test_task_modules_import_with_server_services_installed(
    plugin_env: types.SimpleNamespace,
) -> None:
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.service_tasks",
        "from qdash.plugin_sdk import get_services\n\nSERVICES = get_services()\n"
        + _task_source("LabProbe", "LabProbe", "lab", "module"),
    )
    _add_tasks("lab-tasks", "lab", f"{_PLUGIN_PREFIX}.service_tasks")

    ensure_backend_tasks_loaded("lab")

    assert isinstance(sys.modules[f"{_PLUGIN_PREFIX}.service_tasks"].SERVICES, ServerServices)
    assert _origin("lab", "LabProbe") == "module"


def _inheriting_backend(name: str, lender: str) -> None:
    register_plugin(
        PluginSpec(
            id=f"{name}-plugin",
            name=name,
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name=name,
                    adapter="qdash.plugin_sdk:BaseBackend",
                    manifest=BackendManifest(name=name, inherits_tasks_from=lender),
                ),
            ),
        )
    )


@pytest.mark.usefixtures("plugin_env")
def test_cyclic_task_inheritance_names_the_cycle() -> None:
    _inheriting_backend("alpha", "beta")
    _inheriting_backend("beta", "alpha")

    with pytest.raises(ValueError, match="Cyclic task inheritance: alpha -> beta -> alpha"):
        ensure_backend_tasks_loaded("alpha")

    assert loader._loading == []
    assert not {"alpha", "beta"} & loader._loaded_backends


def test_local_directories_override_task_specs_which_override_task_modules(
    plugin_env: types.SimpleNamespace,
) -> None:
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.module_tasks",
        _task_source("ModuleShared", "Shared", "lab", "module")
        + _task_source("ModuleOnly", "ModuleOnly", "lab", "module")
        + _task_source("ModuleLocal", "Local", "lab", "module"),
    )
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.extra_tasks",
        _task_source("ExtraShared", "Shared", "lab", "task_spec")
        + _task_source("ExtraLocal", "Local", "lab", "task_spec"),
    )
    local = plugin_env.extra_root / "lab" / "local.py"
    local.parent.mkdir()
    local.write_text(_task_source("LocalOverride", "Local", "lab", "local"))
    plugin_env.write_backend_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {_PLUGIN_PREFIX}.module_tasks
        """
    )
    _add_tasks("lab-extra", "lab", f"{_PLUGIN_PREFIX}.extra_tasks")

    ensure_backend_tasks_loaded("lab")

    assert _origin("lab", "ModuleOnly") == "module"
    assert _origin("lab", "Shared") == "task_spec"
    assert _origin("lab", "Local") == "local"


def test_task_specs_load_only_for_the_requested_backend(
    plugin_env: types.SimpleNamespace,
) -> None:
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.lab_tasks", _task_source("LabProbe", "LabProbe", "lab", "task_spec")
    )
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.other_tasks", "raise RuntimeError('wrong backend')\n"
    )
    _add_tasks("other-extra", "other", f"{_PLUGIN_PREFIX}.other_tasks")
    _add_tasks("lab-extra", "lab", f"{_PLUGIN_PREFIX}.lab_tasks")

    ensure_backend_tasks_loaded("lab")

    assert _origin("lab", "LabProbe") == "task_spec"
    assert f"{_PLUGIN_PREFIX}.other_tasks" not in sys.modules


@pytest.mark.parametrize(
    "module", ["", "my_lab..tasks", "my_lab.class", " my_lab.tasks", "my-lab.tasks", "my_lab:tasks"]
)
def test_malformed_task_module_raises_before_importing(
    plugin_env: types.SimpleNamespace, module: str
) -> None:
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.tasks", _task_source("LabProbe", "LabProbe", "lab", "module")
    )
    plugin_env.write_backend_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {_PLUGIN_PREFIX}.tasks
              - {json.dumps(module)}
        """
    )

    with pytest.raises(ValueError, match=r"task module .* is malformed"):
        ensure_backend_tasks_loaded("lab")

    assert "lab" not in loader._loaded_backends
    assert f"{_PLUGIN_PREFIX}.tasks" not in sys.modules


def test_missing_task_module_raises_and_retries_on_the_next_call(
    plugin_env: types.SimpleNamespace,
) -> None:
    plugin_env.write_backend_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {_PLUGIN_PREFIX}.late_tasks
        """
    )

    with pytest.raises(ImportError, match=f"task module '{_PLUGIN_PREFIX}.late_tasks'"):
        ensure_backend_tasks_loaded("lab")
    assert "lab" not in loader._loaded_backends

    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.late_tasks", _task_source("LabProbe", "LabProbe", "lab", "module")
    )
    importlib.invalidate_caches()
    ensure_backend_tasks_loaded("lab")

    assert _origin("lab", "LabProbe") == "module"


_HOOKED_TASKS = textwrap.dedent(
    """
    from qdash.plugin_sdk import BaseTask

    calls = []


    class Own(BaseTask):
        name = "Own"
        backend = "lab"
        task_type = "qubit"


    def on_tasks_loaded(backend):
        calls.append((backend, sorted(BaseTask.registry.get(backend, {}))))
    """
)


def test_own_task_module_hook_runs_once_after_every_task_source(
    plugin_env: types.SimpleNamespace,
) -> None:
    plugin_env.write_module(f"{_PLUGIN_PREFIX}.own_tasks", _HOOKED_TASKS)
    plugin_env.write_module(f"{_PLUGIN_PREFIX}.other_tasks", _HOOKED_TASKS.replace("Own", "Other"))
    local = plugin_env.extra_root / "lab" / "local.py"
    local.parent.mkdir()
    local.write_text(_task_source("Local", "Local", "lab", "local"))
    register_plugin(
        PluginSpec(
            id="lab-backend",
            name="Lab backend",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name="lab",
                    adapter="lab_backend:LabBackend",
                    task_modules=(f"{_PLUGIN_PREFIX}.own_tasks",),
                ),
            ),
        )
    )
    _add_tasks("lab-extra", "lab", f"{_PLUGIN_PREFIX}.other_tasks")

    ensure_backend_tasks_loaded("lab")
    ensure_backend_tasks_loaded("lab")

    # Only the backend's own module is called back, after the plugin and local tasks loaded.
    assert sys.modules[f"{_PLUGIN_PREFIX}.own_tasks"].calls == [("lab", ["Local", "Other", "Own"])]
    assert sys.modules[f"{_PLUGIN_PREFIX}.other_tasks"].calls == []


def test_emulator_loads_qubex_and_its_task_modules_before_routing(
    plugin_env: types.SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_installed_plugins(monkeypatch)
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.qubex_tasks", _task_source("PluginT1", "CheckT1", "qubex", "plugin")
    )
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.emulator_tasks",
        _task_source("EmulatorExtra", "EmulatorExtra", "qubex_emulator", "plugin"),
    )
    plugin_env.write_backend_yaml(
        f"""
        backends:
          qubex:
            task_modules:
              - {_PLUGIN_PREFIX}.qubex_tasks
          qubex_emulator:
            task_modules:
              - {_PLUGIN_PREFIX}.emulator_tasks
            tasks:
              One Qubit:
                - CheckT1
                - EmulatorExtra
        """
    )

    ensure_backend_tasks_loaded("qubex_emulator")

    assert _origin("qubex_emulator", "EmulatorExtra") == "plugin"
    assert _origin("qubex_emulator", "CheckT1") == "plugin"


def test_failed_plugin_import_rolls_back_its_registrations(
    plugin_env: types.SimpleNamespace,
) -> None:
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.healthy", _task_source("Healthy", "Healthy", "lab", "module")
    )
    broken = _task_source("Partial", "Partial", "lab", "module")
    plugin_env.write_module(f"{_PLUGIN_PREFIX}.broken", broken + "raise RuntimeError('boom')\n")
    plugin_env.write_backend_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {_PLUGIN_PREFIX}.healthy
              - {_PLUGIN_PREFIX}.broken
        """
    )

    with pytest.raises(RuntimeError, match="boom"):
        ensure_backend_tasks_loaded("lab")

    assert BaseTask.registry.get("lab", {}) == {}
    assert "lab" not in loader._loaded_backends

    plugin_env.write_module(f"{_PLUGIN_PREFIX}.broken", broken)
    importlib.invalidate_caches()
    ensure_backend_tasks_loaded("lab")

    assert _origin("lab", "Healthy") == "module"
    assert _origin("lab", "Partial") == "module"


def test_declared_order_wins_when_an_earlier_module_imports_a_later_one(
    plugin_env: types.SimpleNamespace,
) -> None:
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.later", _task_source("LaterShared", "Shared", "lab", "later")
    )
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.first",
        f"from {_PLUGIN_PREFIX} import later  # noqa: F401\n"
        + _task_source("FirstShared", "Shared", "lab", "first"),
    )
    plugin_env.write_backend_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {_PLUGIN_PREFIX}.first
              - {_PLUGIN_PREFIX}.later
        """
    )

    ensure_backend_tasks_loaded("lab")

    assert _origin("lab", "Shared") == "later"


def _write_package_with_task_submodule(plugin_env: types.SimpleNamespace, origin: str) -> None:
    """Write ``<prefix>.pkg`` whose ``__init__`` imports ``Shared`` from ``.tasks``."""
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.pkg.tasks", _task_source("PackageShared", "Shared", "lab", origin)
    )
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.pkg.__init__", "from .tasks import PackageShared  # noqa: F401\n"
    )


def test_retry_after_rollback_reruns_a_package_init(plugin_env: types.SimpleNamespace) -> None:
    _write_package_with_task_submodule(plugin_env, "package")
    plugin_env.write_backend_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {_PLUGIN_PREFIX}.pkg
              - {_PLUGIN_PREFIX}.late_tasks
        """
    )

    with pytest.raises(ImportError, match="late_tasks"):
        ensure_backend_tasks_loaded("lab")
    assert BaseTask.registry.get("lab", {}) == {}

    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.late_tasks", _task_source("LateProbe", "LateProbe", "lab", "module")
    )
    importlib.invalidate_caches()
    ensure_backend_tasks_loaded("lab")

    assert _origin("lab", "Shared") == "package"
    assert _origin("lab", "LateProbe") == "module"


def test_declared_package_wins_over_an_earlier_module_that_imports_it(
    plugin_env: types.SimpleNamespace,
) -> None:
    _write_package_with_task_submodule(plugin_env, "package")
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.first",
        f"import {_PLUGIN_PREFIX}.pkg  # noqa: F401\n"
        + _task_source("FirstShared", "Shared", "lab", "first"),
    )
    plugin_env.write_backend_yaml(
        f"""
        backends:
          lab:
            task_modules:
              - {_PLUGIN_PREFIX}.first
              - {_PLUGIN_PREFIX}.pkg
        """
    )

    ensure_backend_tasks_loaded("lab")

    assert _origin("lab", "Shared") == "package"


@pytest.mark.parametrize("order", [("qubex", "qubex_emulator"), ("qubex_emulator", "qubex")])
def test_qubex_local_override_wins_in_either_load_order(
    plugin_env: types.SimpleNamespace, order: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_installed_plugins(monkeypatch)
    plugin_env.write_module(
        f"{_PLUGIN_PREFIX}.qubex_tasks", _task_source("PluginT1", "CheckT1", "qubex", "plugin")
    )
    local = plugin_env.extra_root / "qubex" / "local_t1.py"
    local.parent.mkdir()
    local.write_text(_task_source("LocalT1", "CheckT1", "qubex", "local"))
    plugin_env.write_backend_yaml(
        f"""
        backends:
          qubex:
            task_modules:
              - {_PLUGIN_PREFIX}.qubex_tasks
          qubex_emulator:
            tasks:
              One Qubit:
                - CheckT1
        """
    )

    for backend in order:
        ensure_backend_tasks_loaded(backend)

    assert _origin("qubex", "CheckT1") == "local"
    assert _origin("qubex_emulator", "CheckT1") == "local"
    assert loader._loaded_backends == {"qubex", "qubex_emulator"}


_PLUGIN_BACKEND = textwrap.dedent(
    """
    from qdash.plugin_sdk import BaseBackend


    class LabBackend(BaseBackend):
        name = "lab"

        def __init__(self, config):
            self.config = config

        def connect(self):
            pass

        def disconnect(self):
            pass

        @property
        def is_connected(self):
            return True

        def version(self):
            return "lab-1"

        def get_instance(self):
            return "lab-instrument"
    """
)

_PLUGIN_TASK = textwrap.dedent(
    """
    from qdash.plugin_sdk import BaseTask, PostProcessResult, PreProcessResult, RunResult


    class LabProbe(BaseTask):
        name = "LabProbe"
        backend = "lab"
        task_type = "qubit"

        def preprocess(self, backend, qid):
            return PreProcessResult(input_parameters={})

        def postprocess(self, backend, execution_id, run_result, qid):
            return PostProcessResult(output_parameters={})

        def run(self, backend, qid):
            return RunResult(raw_result={"instance": backend.get_instance(), "qid": qid})

        def batch_run(self, backend, qids):
            return RunResult(raw_result=None)
    """
)

_PLUGIN_SCRIPT = textwrap.dedent(
    """
    import json
    import sys
    from pathlib import Path

    sys.modules["qubex"] = None
    sys.modules["qxcore"] = None

    from qdash.common.config.loader import ConfigLoader

    ConfigLoader._CONFIG_DIR = Path(sys.argv[1])

    from qdash.workflow.backends.registry import build_backend
    from qdash.workflow.calibtasks import ensure_backend_tasks_loaded, generate_task_instances

    backend = build_backend("lab", {})
    ensure_backend_tasks_loaded("lab")
    task = generate_task_instances(["LabProbe"], {"LabProbe": {}}, "lab")["LabProbe"]
    print(json.dumps({
        "backend": type(backend).__name__,
        "raw": task.run(backend, "0").raw_result,
        "loaded": sorted(
            name for name in sys.modules
            if name.startswith(("qdash_qubex.tasks", "qdash_qubex_emulator.tasks"))
        ),
    }))
    """
)


def test_plugin_backend_adapter_and_task_modules_run_without_qubex(tmp_path: Path) -> None:
    package = tmp_path / "site-packages" / "lab_plugin"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "backend.py").write_text(_PLUGIN_BACKEND)
    (package / "tasks.py").write_text(_PLUGIN_TASK)
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    (config_dir / "app" / "plugins.yaml").write_text(
        textwrap.dedent(
            """
            default_backend: lab
            backends:
              lab:
                adapter: "lab_plugin.backend:LabBackend"
                task_modules:
                  - lab_plugin.tasks
                tasks:
                  One Qubit:
                    - LabProbe
            """
        )
    )
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            filter(None, [str(package.parent), os.environ.get("PYTHONPATH")])
        ),
        "CALIB_TASKS_EXTRA_PATHS": "",
    }

    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _PLUGIN_SCRIPT, str(config_dir)],
        capture_output=True,
        check=False,
        cwd=REPO_ROOT,
        env=env,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {
        "backend": "LabBackend",
        "raw": {"instance": "lab-instrument", "qid": "0"},
        "loaded": [],
    }


def _write_task_package(plugin_env: types.SimpleNamespace, package: str, *sources: str) -> Path:
    """Write ``package`` whose ``__init__`` imports a ``tasks`` module holding ``sources``."""
    plugin_env.write_module(f"{package}.tasks", "\n".join(sources))
    path = Path(plugin_env.plugin_root).joinpath(*package.split("."))
    (path / "__init__.py").write_text("from . import tasks  # noqa: F401\n")
    return path


def _lab_backends(plugin_env: types.SimpleNamespace, disabled: list[str]) -> tuple[Path, Path]:
    """``lab_hw`` defines HwA, HwB, and Shared; ``lab_sim`` inherits from it, defines
    SimOnly and its own Shared, and ``plugins.yaml`` lists no task for either."""
    hw = _write_task_package(
        plugin_env,
        f"{_PLUGIN_PREFIX}.hw",
        _task_source("HwA", "HwA", "lab_hw", "hw"),
        _task_source("HwB", "HwB", "lab_hw", "hw"),
        _task_source("HwShared", "Shared", "lab_hw", "hw"),
    )
    sim = _write_task_package(
        plugin_env,
        f"{_PLUGIN_PREFIX}.sim",
        _task_source("SimOnly", "SimOnly", "lab_sim", "sim"),
        _task_source("SimShared", "Shared", "lab_sim", "sim"),
    )
    register_plugin(
        PluginSpec(
            id="lab",
            name="lab",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name="lab_hw",
                    adapter="qdash.plugin_sdk:BaseBackend",
                    task_modules=(f"{_PLUGIN_PREFIX}.hw",),
                ),
                BackendSpec(
                    name="lab_sim",
                    adapter="qdash.plugin_sdk:BaseBackend",
                    manifest=BackendManifest(name="lab_sim", inherits_tasks_from="lab_hw"),
                    task_modules=(f"{_PLUGIN_PREFIX}.sim",),
                ),
            ),
        )
    )
    plugin_env.write_backend_yaml(
        f"backends:\n  lab_sim:\n    disabled_tasks: {json.dumps(disabled)}\n"
        if disabled
        else "backends: {}\n"
    )
    return hw, sim


@pytest.mark.parametrize(
    ("disabled", "expected"),
    [
        ([], {"HwA": "hw", "HwB": "hw", "Shared": "sim", "SimOnly": "sim"}),
        (["HwB"], {"HwA": "hw", "Shared": "sim", "SimOnly": "sim"}),
    ],
)
def test_opt_out_inheritance_agrees_across_worker_catalog_and_api(
    plugin_env: types.SimpleNamespace,
    tmp_path: Path,
    disabled: list[str],
    expected: dict[str, str],
) -> None:
    """Without a task list, a borrower inherits every lender task it lacks, minus disabled."""
    from qdash.api.lib.task_catalog import build_task_catalog
    from qdash.api.services.task_file_service import TaskFileService

    hw, sim = _lab_backends(plugin_env, disabled)

    ensure_backend_tasks_loaded("lab_sim")
    worker = {name: _origin("lab_sim", name) for name in BaseTask.registry["lab_sim"]}

    empty = tmp_path / "base"
    empty.mkdir()
    catalog = build_task_catalog(empty, packages={"lab_hw": hw, "lab_sim": sim})
    catalog_names = sorted(str(task["name"]) for task in catalog["backends"]["lab_sim"])

    service = TaskFileService(calibtasks_base_path=empty, extra_paths=[])
    api = sorted(task.name for task in service.list_task_info("lab_sim", enabled_only=True).tasks)

    assert worker == expected
    assert catalog_names == sorted(expected)
    assert api == sorted(expected)
    assert sorted(service.enabled_task_names("lab_sim")) == sorted(expected)
