"""Tests for the contract-validated backend registry and ``plugins.yaml`` adapters."""

import sys
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import EntryPoints
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from typing_extensions import override

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.plugins import clear_plugin_registry_cache, discover_plugins, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendSpec,
    BaseBackend,
    ExecutionConfigProtocol,
    PluginSpec,
    ServicesUnavailableError,
    get_services,
)
from qdash.plugin_sdk.runtime import clear_services, install_services
from qdash.repository.plugin_services import ServerServices
from qdash.workflow import backends as backend_pkg
from qdash.workflow.backends import registry
from qdash.workflow.backends.adapters import resource_wiring_path
from qdash.workflow.backends.factory import create_backend, create_backend_for_execution
from qdash.workflow.backends.registry import (
    BackendRegistrationError,
    available_backends,
    parse_adapter,
    register_backend,
)
from qdash.workflow.engine.config import CalibConfig
from qdash_qubex.backend import QubexBackend
from qdash_qubex.config.paths import qubex_wiring_path
from qdash_qubex_emulator.backend import QubexEmulatorBackend

ADAPTERS = "qdash_test_backend_adapters"
REPO_PLUGINS_YAML = Path(__file__).resolve().parents[4] / "config" / "app" / "plugins.yaml"


class CustomBackend(BaseBackend):
    name = "custom"

    def __init__(self, config: Mapping[str, Any]) -> None:
        self.config = config
        self.prepared: list[str] = []

    @override
    def connect(self) -> None:
        pass

    @override
    def disconnect(self) -> None:
        pass

    @property
    @override
    def is_connected(self) -> bool:
        return False

    @override
    def version(self) -> str:
        return "custom-1"

    @override
    def get_instance(self) -> object:
        return object()

    @override
    def prepare_for_execution(self, config: ExecutionConfigProtocol, task_manager_id: str) -> None:
        self.prepared.append(task_manager_id)


class AbstractCustomBackend(BaseBackend):
    """Leaves every abstract method unimplemented."""


class NotABackend:
    def __init__(self, config: Mapping[str, Any]) -> None:
        self.config = config


class MuxAwareBackend(CustomBackend):
    def __init__(self, config: Mapping[str, Any], *, mux_mapping: object = None) -> None:
        super().__init__(config)
        self.mux_mapping = mux_mapping


class ImportFailingBackend(CustomBackend):
    def __init__(self, config: Mapping[str, Any]) -> None:
        super().__init__(config)
        raise ImportError("hardware_sdk")


def make_custom(config: Mapping[str, Any]) -> BaseBackend:
    return CustomBackend({**config, "from_factory": True})


def make_mux_aware(config: Mapping[str, Any], mux_mapping: object = None) -> BaseBackend:
    return MuxAwareBackend(config, mux_mapping=mux_mapping)


def make_with_options(config: Mapping[str, Any], **options: object) -> BaseBackend:
    return CustomBackend({**config, **options})


def make_wrong(config: Mapping[str, Any]) -> object:
    return NotABackend(config)


InstallPlugins = Callable[..., None]
FROM_MY_LAB = "plugin 'my-lab'"


@pytest.fixture
def install_plugins() -> InstallPlugins:
    """Register plugins, each given as ``(plugin_id, {backend: adapter})``."""

    def install(*plugins: tuple[str, Mapping[str, str]]) -> None:
        for plugin_id, backends in plugins:
            register_plugin(
                PluginSpec(
                    id=plugin_id,
                    name=plugin_id,
                    version="1",
                    sdk_api_version=PLUGIN_SDK_API_VERSION,
                    backends=tuple(
                        BackendSpec(name=name, adapter=adapter)
                        for name, adapter in backends.items()
                    ),
                )
            )

    return install


WriteBackendYaml = Callable[[Mapping[str, Mapping[str, Any]]], None]


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Start each test with no registrations or ``plugins.yaml``, and only workspace plugins.

    The qubex and qubex_emulator backends come from the installed workspace plugins.
    """
    monkeypatch.setattr(registry, "_registered", {})
    clear_plugin_registry_cache()
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    adapters = ModuleType(ADAPTERS)
    for name, value in {
        "CustomBackend": CustomBackend,
        "AbstractCustomBackend": AbstractCustomBackend,
        "BaseBackend": BaseBackend,
        "NotABackend": NotABackend,
        "MuxAwareBackend": MuxAwareBackend,
        "ImportFailingBackend": ImportFailingBackend,
        "make_custom": make_custom,
        "make_mux_aware": make_mux_aware,
        "make_with_options": make_with_options,
        "make_wrong": make_wrong,
        "Namespace": SimpleNamespace(Backend=CustomBackend),
        "NOT_CALLABLE": "not callable",
    }.items():
        setattr(adapters, name, value)
    monkeypatch.setitem(sys.modules, ADAPTERS, adapters)
    yield
    clear_plugin_registry_cache()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()


@pytest.fixture
def write_backend_yaml(tmp_path: Path) -> WriteBackendYaml:
    def write(backends: Mapping[str, Mapping[str, Any]]) -> None:
        path = tmp_path / "config" / "app" / "plugins.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"default_backend": "qubex", "backends": {k: dict(v) for k, v in backends.items()}}
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()

    return write


def _config(backend_name: str) -> CalibConfig:
    return CalibConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0", "1"],
        execution_id="exec-1",
        project_id="project-1",
        backend_name=backend_name,
    )


def test_public_api_is_exported_from_backend_package() -> None:
    assert backend_pkg.available_backends is available_backends
    assert backend_pkg.register_backend is register_backend
    assert backend_pkg.BackendRegistrationError is BackendRegistrationError
    assert issubclass(BackendRegistrationError, ValueError)
    assert not hasattr(backend_pkg, "BACKEND_ENTRY_POINT_GROUP")


def test_missing_backend_yaml_falls_back_to_plugins_and_registrations() -> None:
    assert available_backends() == ("demo_emulator", "qubex", "qubex_emulator")

    register_backend("in_process", CustomBackend)

    assert available_backends() == ("demo_emulator", "in_process", "qubex", "qubex_emulator")
    assert isinstance(create_backend("in_process", {}), CustomBackend)


def test_core_builds_in_no_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()

    assert available_backends() == ()
    assert not hasattr(registry, "_DEFAULT_ADAPTER_SPECS")
    with pytest.raises(ValueError, match="Unsupported BACKEND: 'qubex_emulator'"):
        create_backend("qubex_emulator", {})


def test_creates_qubex_emulator_backend_from_its_plugin() -> None:
    backend = create_backend("qubex_emulator", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, QubexEmulatorBackend)
    assert backend.config == {"chip_id": "chip-1"}


def test_creates_qubex_backend_from_its_plugin_with_mux_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("qdash_qubex.backend.QubexBackend", MuxAwareBackend)
    mapping = MagicMock()
    config = {"chip_id": "chip-1"}

    backend = create_backend("qubex", config, mux_mapping=mapping)

    assert isinstance(backend, MuxAwareBackend)
    assert backend.config == config
    assert backend.mux_mapping is mapping


def test_entries_without_adapter_keep_the_default_sources(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml(
        {"qubex": {"description": "hw"}, "qubex_emulator": {"tasks": {"One": ["CheckT1"]}}}
    )

    assert available_backends() == ("demo_emulator", "qubex", "qubex_emulator")
    assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)


def test_default_backends_load_through_explicit_adapters(
    write_backend_yaml: WriteBackendYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash_qubex.backend.QubexBackend", MuxAwareBackend)
    write_backend_yaml(
        {
            "qubex": {"adapter": "qdash_qubex.backend:QubexBackend"},
            "qubex_emulator": {"adapter": "qdash_qubex_emulator.backend:QubexEmulatorBackend"},
        }
    )
    mapping = MagicMock()

    qubex = create_backend("qubex", {"chip_id": "chip-1"}, mux_mapping=mapping)
    emulator = create_backend("qubex_emulator", {"chip_id": "chip-1"}, mux_mapping=mapping)

    assert available_backends() == ("demo_emulator", "qubex", "qubex_emulator")
    assert isinstance(qubex, MuxAwareBackend)
    assert qubex.mux_mapping is mapping
    assert isinstance(emulator, QubexEmulatorBackend)
    assert emulator.config == {"chip_id": "chip-1"}


def test_repository_backend_yaml_names_no_adapter_for_plugin_backends() -> None:
    backends = yaml.safe_load(REPO_PLUGINS_YAML.read_text(encoding="utf-8"))["backends"]

    # qubex and qubex_emulator come from their qdash.plugins plugins.
    assert "adapter" not in backends["qubex"]
    assert "adapter" not in backends["qubex_emulator"]


def test_workspace_plugins_provide_the_qubex_backends() -> None:
    backends = sorted(
        (spec.id, backend.name, backend.adapter)
        for spec in discover_plugins()
        for backend in spec.backends
    )
    assert backends == [
        ("demo_emulator", "demo_emulator", "qdash_demo_emulator.backend:DemoEmulatorBackend"),
        ("qubex", "qubex", "qdash_qubex.backend:QubexBackend"),
        (
            "qubex_emulator",
            "qubex_emulator",
            "qdash_qubex_emulator.backend:QubexEmulatorBackend",
        ),
    ]
    assert registry.backend_class("qubex") is QubexBackend
    assert registry.backend_class("qubex_emulator") is QubexEmulatorBackend


@pytest.mark.parametrize("name", ["qubex", "qubex_emulator"])
def test_adapter_replaces_default_source(write_backend_yaml: WriteBackendYaml, name: str) -> None:
    write_backend_yaml({name: {"adapter": f"{ADAPTERS}:CustomBackend"}})

    backend = create_backend(name, {"chip_id": "chip-1"})

    assert isinstance(backend, CustomBackend)
    assert available_backends() == ("demo_emulator", "qubex", "qubex_emulator")


@pytest.mark.parametrize("name", ["qubex", "qubex_emulator"])
def test_default_backend_adapter_is_contract_checked(
    write_backend_yaml: WriteBackendYaml, name: str
) -> None:
    write_backend_yaml({name: {"adapter": f"{ADAPTERS}:NotABackend"}})

    with pytest.raises(BackendRegistrationError, match="is not a BaseBackend subclass"):
        create_backend(name, {})


def test_construction_import_error_propagates_unchanged(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"custom": {"adapter": f"{ADAPTERS}:ImportFailingBackend"}})

    with pytest.raises(ImportError, match=r"^hardware_sdk$"):
        create_backend("custom", {})


@pytest.mark.parametrize("attribute", ["MuxAwareBackend", "make_mux_aware"])
def test_mux_mapping_is_forwarded_to_targets_that_declare_it(
    write_backend_yaml: WriteBackendYaml, attribute: str
) -> None:
    write_backend_yaml({"hardware": {"adapter": f"{ADAPTERS}:{attribute}"}})
    mapping = MagicMock()

    backend = create_backend("hardware", {"chip_id": "chip-1"}, mux_mapping=mapping)

    assert isinstance(backend, MuxAwareBackend)
    assert backend.config == {"chip_id": "chip-1"}
    assert backend.mux_mapping is mapping


@pytest.mark.parametrize("attribute", ["CustomBackend", "make_custom", "make_with_options"])
def test_mux_mapping_is_not_passed_to_targets_without_the_parameter(
    write_backend_yaml: WriteBackendYaml, attribute: str
) -> None:
    write_backend_yaml({"simple": {"adapter": f"{ADAPTERS}:{attribute}"}})

    backend = create_backend("simple", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, CustomBackend)
    assert "mux_mapping" not in backend.config


def test_registered_target_receives_mux_mapping_when_declared() -> None:
    register_backend("in_process", MuxAwareBackend)
    mapping = MagicMock()

    backend = create_backend("in_process", {}, mux_mapping=mapping)

    assert isinstance(backend, MuxAwareBackend)
    assert backend.mux_mapping is mapping


def test_entries_without_adapter_are_not_backends(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"tasks_only": {"description": "lists tasks, no adapter"}})

    assert available_backends() == ("demo_emulator", "qubex", "qubex_emulator")
    with pytest.raises(ValueError, match="Unsupported BACKEND: 'tasks_only'"):
        create_backend("tasks_only", {})


def test_loads_backend_subclass_from_adapter(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"custom": {"adapter": f"{ADAPTERS}:CustomBackend"}})

    backend = create_backend("custom", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, CustomBackend)
    assert backend.config == {"chip_id": "chip-1"}
    assert available_backends() == ("custom", "demo_emulator", "qubex", "qubex_emulator")


def test_loads_factory_callable_from_adapter(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"via_factory": {"adapter": f"{ADAPTERS}:make_custom"}})

    backend = create_backend("via_factory", {"chip_id": "chip-1"})

    assert isinstance(backend, CustomBackend)
    assert backend.config == {"chip_id": "chip-1", "from_factory": True}


def test_adapter_resolves_dotted_attribute_path(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"nested": {"adapter": f"{ADAPTERS}:Namespace.Backend"}})

    assert isinstance(create_backend("nested", {}), CustomBackend)


def test_adapter_module_is_imported_only_when_selected(
    write_backend_yaml: WriteBackendYaml, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = f"qdash_lazy_adapter_{uuid.uuid4().hex}"
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / f"{module}.py").write_text(
        "from qdash_qubex_emulator.backend import QubexEmulatorBackend\n\n\n"
        "def make(config):\n    return QubexEmulatorBackend(config)\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(plugin_dir))
    write_backend_yaml({"lazy": {"adapter": f"{module}:make"}})

    try:
        assert available_backends() == ("demo_emulator", "lazy", "qubex", "qubex_emulator")
        assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
        assert module not in sys.modules

        assert isinstance(create_backend("lazy", {}), QubexEmulatorBackend)
        assert module in sys.modules
    finally:
        sys.modules.pop(module, None)


def test_unimportable_adapter_affects_only_its_backend(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"broken": {"adapter": "qdash_missing_adapter_module:Backend"}})

    assert available_backends() == ("broken", "demo_emulator", "qubex", "qubex_emulator")
    assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
    with pytest.raises(ImportError, match="'broken' could not be imported"):
        create_backend("broken", {})


def test_other_pools_unimportable_default_adapter_does_not_block_this_backend(
    tmp_path: Path,
) -> None:
    """A shared ``plugins.yaml`` names adapters for backends on other work pools.

    The worker for ``qubex_emulator`` lacks the default backend's adapter in its
    environment; it must still build, describe and reserve its own backend.
    """
    path = tmp_path / "config" / "app" / "plugins.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "default_backend": "other_pool",
        "backends": {
            "other_pool": {
                "adapter": "qdash_missing_other_pool_adapter:Backend",
                "work_pool": "other-pool",
            },
            "qubex_emulator": {"work_pool": "emulator-pool"},
        },
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()

    assert "other_pool" in available_backends()
    assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
    assert registry.backend_class("qubex_emulator") is QubexEmulatorBackend
    assert resource_wiring_path("chip-1", "qubex_emulator") == qubex_wiring_path("chip-1")
    assert "qdash_missing_other_pool_adapter" not in sys.modules

    # Requesting the other pool's backend, explicitly or as the default, still fails clearly.
    for request in (
        lambda: create_backend("other_pool", {}),
        lambda: registry.backend_class("other_pool"),
        lambda: resource_wiring_path("chip-1"),
    ):
        with pytest.raises(ImportError, match="'other_pool' could not be imported") as exc_info:
            request()
        assert "qdash_missing_other_pool_adapter" in str(exc_info.value.__cause__)


def test_missing_adapter_attribute_is_rejected(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"custom": {"adapter": f"{ADAPTERS}:Missing"}})

    with pytest.raises(BackendRegistrationError, match="has no attribute 'Missing'"):
        create_backend("custom", {})


@pytest.mark.parametrize(
    "adapter",
    [
        "",
        "my_lab.backend",
        "my_lab.backend:",
        ":MyBackend",
        ".my_lab:MyBackend",
        "my_lab.:MyBackend",
        "my_lab..backend:MyBackend",
        "my_lab.backend:MyBackend.",
        "my_lab.backend:My-Backend",
        "my-lab.backend:MyBackend",
        " my_lab.backend:MyBackend",
        "my_lab.backend:MyBackend:extra",
        "my_lab.class:MyBackend",
        "my_lab/backend.py:MyBackend",
    ],
)
def test_rejects_malformed_adapter(write_backend_yaml: WriteBackendYaml, adapter: str) -> None:
    write_backend_yaml({"custom": {"adapter": adapter}})

    with pytest.raises(BackendRegistrationError, match="is malformed"):
        available_backends()


@pytest.mark.parametrize(
    ("adapter", "module", "attribute"),
    [
        ("my_lab.backend:MyBackend", "my_lab.backend", "MyBackend"),
        ("lab:factories.make", "lab", "factories.make"),
    ],
)
def test_parses_well_formed_adapter(adapter: str, module: str, attribute: str) -> None:
    spec = parse_adapter("custom", adapter)

    assert (spec.module, spec.attribute) == (module, attribute)


@pytest.mark.parametrize(
    ("attribute", "message"),
    [
        ("NotABackend", "is not a BaseBackend subclass"),
        ("AbstractCustomBackend", "is abstract"),
        ("BaseBackend", "is abstract"),
        ("NOT_CALLABLE", "neither a BaseBackend subclass nor a callable"),
    ],
)
def test_rejects_adapter_targets_that_break_the_contract(
    write_backend_yaml: WriteBackendYaml, attribute: str, message: str
) -> None:
    write_backend_yaml({"bad": {"adapter": f"{ADAPTERS}:{attribute}"}})

    with pytest.raises(BackendRegistrationError, match=message):
        create_backend("bad", {})


def test_rejects_factory_returning_non_backend(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"bad_factory": {"adapter": f"{ADAPTERS}:make_wrong"}})

    with pytest.raises(BackendRegistrationError, match="returned NotABackend, not a BaseBackend"):
        create_backend("bad_factory", {})


@pytest.mark.parametrize("name", ["My_Backend", "1backend", "my-backend", "_custom"])
def test_rejects_invalid_adapter_backend_names(
    write_backend_yaml: WriteBackendYaml, name: str
) -> None:
    write_backend_yaml({name: {"adapter": f"{ADAPTERS}:CustomBackend"}})

    with pytest.raises(BackendRegistrationError, match="Invalid backend name"):
        available_backends()


@pytest.mark.parametrize("name", ["", "Custom", "custom-backend", "_custom", " custom"])
def test_register_backend_rejects_invalid_names(name: str) -> None:
    with pytest.raises(BackendRegistrationError, match="Invalid backend name"):
        register_backend(name, CustomBackend)


def test_register_backend_replaces_the_qubex_emulator_plugin() -> None:
    register_backend("qubex_emulator", CustomBackend)

    assert isinstance(create_backend("qubex_emulator", {}), CustomBackend)


def test_register_backend_replaces_the_qubex_plugin() -> None:
    sentinel = CustomBackend({"registered": True})
    register_backend("qubex", lambda config: sentinel)

    assert create_backend("qubex", {}) is sentinel


def test_adapter_conflicting_with_registered_backend_is_rejected(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    register_backend("custom", CustomBackend)
    write_backend_yaml({"custom": {"adapter": f"{ADAPTERS}:CustomBackend"}})

    with pytest.raises(BackendRegistrationError, match=r"conflicts with register_backend\(\)"):
        available_backends()


def test_register_backend_requires_overwrite_to_replace() -> None:
    register_backend("custom", CustomBackend)

    with pytest.raises(BackendRegistrationError, match="already registered"):
        register_backend("custom", CustomBackend)

    sentinel = CustomBackend({"replaced": True})
    register_backend("custom", lambda config: sentinel, overwrite=True)
    assert create_backend("custom", {}) is sentinel


@pytest.mark.parametrize(
    ("target", "message"),
    [
        (NotABackend, "is not a BaseBackend subclass"),
        (AbstractCustomBackend, "is abstract"),
        (object(), "neither a BaseBackend subclass nor a callable"),
    ],
)
def test_register_backend_validates_target_eagerly(target: Any, message: str) -> None:
    with pytest.raises(BackendRegistrationError, match=message):
        register_backend("custom", target)
    assert available_backends() == ("demo_emulator", "qubex", "qubex_emulator")


def test_backends_are_listed_in_name_order(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml(
        {
            "zeta": {"adapter": f"{ADAPTERS}:CustomBackend"},
            "alpha": {"adapter": f"{ADAPTERS}:make_custom"},
        }
    )
    register_backend("mid", CustomBackend)

    assert available_backends() == (
        "alpha",
        "demo_emulator",
        "mid",
        "qubex",
        "qubex_emulator",
        "zeta",
    )


def test_unknown_backend_error_lists_available_backends(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"from_yaml": {"adapter": f"{ADAPTERS}:CustomBackend"}})
    register_backend("in_process", CustomBackend)

    with pytest.raises(ValueError, match="Unsupported BACKEND: 'missing'") as exc_info:
        create_backend("missing", {})

    assert str(exc_info.value).endswith(
        "Available backends: 'demo_emulator', 'from_yaml', 'in_process', 'qubex', 'qubex_emulator'."
    )
    assert not isinstance(exc_info.value, BackendRegistrationError)


def test_create_backend_for_execution_uses_adapter_backend(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"custom": {"adapter": f"{ADAPTERS}:CustomBackend"}})
    config = _config("custom")

    backend = create_backend_for_execution(config, "manager-1")

    assert isinstance(backend, CustomBackend)
    assert backend.prepared == ["manager-1"]
    assert backend.config["chip_id"] == "chip-1"
    assert backend.config["qids"] == ["0", "1"]
    assert "note_path" not in backend.config


@pytest.fixture
def frequent_thread_switches() -> Iterator[None]:
    # Switch threads as often as possible so an unguarded dict iteration overlaps a write.
    previous = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        yield
    finally:
        sys.setswitchinterval(previous)


@pytest.mark.usefixtures("frequent_thread_switches")
def test_concurrent_registration_and_discovery_do_not_race(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"from_yaml": {"adapter": f"{ADAPTERS}:CustomBackend"}})
    names = [f"plugin_{i}" for i in range(1000)]
    start = threading.Barrier(4)

    def register_all(offset: int) -> None:
        start.wait()
        for name in names[offset::2]:
            register_backend(name, CustomBackend)

    def discover_repeatedly() -> None:
        start.wait()
        for _ in range(500):
            available_backends()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(register_all, 0),
            pool.submit(register_all, 1),
            pool.submit(discover_repeatedly),
            pool.submit(discover_repeatedly),
        ]
        for future in futures:
            future.result()

    assert available_backends() == tuple(
        sorted([*names, "demo_emulator", "from_yaml", "qubex", "qubex_emulator"])
    )


def test_plugin_backend_is_discovered_and_built(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    mapping = MagicMock()

    backend = create_backend("plugin", {"chip_id": "chip-1"}, mux_mapping=mapping)

    assert available_backends() == ("demo_emulator", "plugin", "qubex", "qubex_emulator")
    assert isinstance(backend, MuxAwareBackend)
    assert backend.mux_mapping is mapping
    assert registry.backend_class("plugin") is MuxAwareBackend


def test_plugin_factory_reports_base_backend_class(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:make_custom"}))

    backend = create_backend("plugin", {})

    assert registry.backend_class("plugin") is BaseBackend
    assert isinstance(backend, CustomBackend)
    assert backend.config == {"from_factory": True}


def test_plugin_adapter_module_is_imported_only_when_selected(
    install_plugins: InstallPlugins, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = f"qdash_lazy_plugin_backend_{uuid.uuid4().hex}"
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / f"{module}.py").write_text(
        "from qdash_qubex_emulator.backend import QubexEmulatorBackend\n\n\n"
        "class LazyBackend(QubexEmulatorBackend):\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(plugin_dir))
    install_plugins(("my-lab", {"lazy": f"{module}:LazyBackend"}))

    try:
        assert available_backends() == ("demo_emulator", "lazy", "qubex", "qubex_emulator")
        assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
        assert module not in sys.modules

        assert registry.backend_class("lazy").__name__ == "LazyBackend"
        assert module in sys.modules
    finally:
        sys.modules.pop(module, None)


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
def test_backend_class_installs_server_services_before_importing_the_adapter(
    install_plugins: InstallPlugins, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = f"qdash_services_plugin_backend_{uuid.uuid4().hex}"
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / f"{module}.py").write_text(
        "from qdash.plugin_sdk import get_services\n"
        "from qdash_qubex_emulator.backend import QubexEmulatorBackend\n\n"
        "SERVICES = get_services()\n\n\n"
        "class ServicesBackend(QubexEmulatorBackend):\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(plugin_dir))
    install_plugins(("my-lab", {"needs_services": f"{module}:ServicesBackend"}))

    try:
        assert registry.backend_class("needs_services").__name__ == "ServicesBackend"
        assert isinstance(sys.modules[module].SERVICES, ServerServices)
    finally:
        sys.modules.pop(module, None)


def test_unimportable_plugin_adapter_names_its_origin(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"broken": "qdash_missing_plugin_backend:Backend"}))

    assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
    with pytest.raises(ImportError, match="'broken' could not be imported") as exc_info:
        create_backend("broken", {})

    assert FROM_MY_LAB in str(exc_info.value)


@pytest.mark.parametrize(
    ("attribute", "message"),
    [
        ("NotABackend", "is not a BaseBackend subclass"),
        ("Missing", "has no attribute 'Missing'"),
        ("make_wrong", "returned NotABackend, not a BaseBackend"),
    ],
)
def test_plugin_adapter_contract_errors_name_the_plugin(
    install_plugins: InstallPlugins, attribute: str, message: str
) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:{attribute}"}))

    with pytest.raises(BackendRegistrationError, match=message) as exc_info:
        create_backend("plugin", {})

    assert FROM_MY_LAB in str(exc_info.value)


def test_backend_yaml_adapter_overrides_plugin(
    install_plugins: InstallPlugins, write_backend_yaml: WriteBackendYaml
) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    write_backend_yaml({"plugin": {"adapter": f"{ADAPTERS}:make_custom"}})

    backend = create_backend("plugin", {})

    assert type(backend) is CustomBackend
    assert backend.config == {"from_factory": True}
    assert available_backends() == ("demo_emulator", "plugin", "qubex", "qubex_emulator")


def test_backend_yaml_entry_without_adapter_keeps_plugin(
    install_plugins: InstallPlugins, write_backend_yaml: WriteBackendYaml
) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:CustomBackend"}))
    write_backend_yaml({"plugin": {"options": {"nshots": 10}}})

    assert isinstance(create_backend("plugin", {}), CustomBackend)


def test_register_backend_overrides_plugin(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    sentinel = CustomBackend({"registered": True})
    register_backend("plugin", lambda config: sentinel)

    assert create_backend("plugin", {}) is sentinel


@pytest.mark.parametrize("name", ["qubex", "qubex_emulator"])
def test_second_plugin_cannot_claim_a_workspace_backend(
    install_plugins: InstallPlugins, name: str
) -> None:
    install_plugins(("rogue", {name: f"{ADAPTERS}:CustomBackend"}))

    with pytest.raises(BackendRegistrationError, match=f"{name!r} is claimed by") as exc_info:
        available_backends()

    assert f"plugin {name!r}" in str(exc_info.value)
    assert "plugin 'rogue'" in str(exc_info.value)


def test_two_plugins_cannot_claim_one_backend(install_plugins: InstallPlugins) -> None:
    install_plugins(
        ("lab-a", {"plugin": f"{ADAPTERS}:CustomBackend"}),
        ("lab-b", {"plugin": f"{ADAPTERS}:make_custom"}),
    )

    with pytest.raises(BackendRegistrationError, match="claimed by") as exc_info:
        create_backend("qubex_emulator", {})

    assert "plugin 'lab-a'" in str(exc_info.value)
    assert "plugin 'lab-b'" in str(exc_info.value)
