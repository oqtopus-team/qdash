"""Tests for the contract-validated backend registry and ``plugins.yaml`` adapters."""

import sys
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import EntryPoint, PathDistribution, entry_points
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from typing_extensions import override

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.plugin_sdk import BaseBackend, ExecutionConfigProtocol
from qdash.workflow import backends as backend_pkg
from qdash.workflow.backends import registry
from qdash.workflow.backends.factory import create_backend, create_backend_for_execution
from qdash.workflow.backends.registry import (
    BackendRegistrationError,
    available_backends,
    parse_adapter,
    register_backend,
)
from qdash.workflow.engine.config import CalibConfig
from qdash_qubex.backend import QubexBackend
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
        raise ImportError("hardware_sdk")


def make_custom(config: Mapping[str, Any]) -> BaseBackend:
    return CustomBackend({**config, "from_factory": True})


def make_mux_aware(config: Mapping[str, Any], mux_mapping: object = None) -> BaseBackend:
    return MuxAwareBackend(config, mux_mapping=mux_mapping)


def make_with_options(config: Mapping[str, Any], **options: object) -> BaseBackend:
    return CustomBackend({**config, **options})


def make_wrong(config: Mapping[str, Any]) -> object:
    return NotABackend(config)


# The qubex and qubex_emulator backends come from the installed workspace plugins.
WORKSPACE_PLUGINS = ("qdash-qubex", "qdash-qubex-emulator")
PLUGIN_ENTRY_POINTS = [
    entry_point
    for entry_point in entry_points(group=registry.ENTRY_POINT_GROUP)
    if entry_point.dist is not None and entry_point.dist.name in WORKSPACE_PLUGINS
]


def _fake_entry_points(installed: list[EntryPoint]) -> Callable[..., list[EntryPoint]]:
    """Stand in for ``entry_points`` with ``installed`` next to the workspace plugins'."""
    visible = [*PLUGIN_ENTRY_POINTS, *installed]

    def select(*, group: str) -> list[EntryPoint]:
        return [entry_point for entry_point in visible if entry_point.group == group]

    return select


InstallEntryPoints = Callable[..., None]
FROM_MY_LAB = "from distribution 'my-lab'"


@pytest.fixture
def install_entry_points(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> InstallEntryPoints:
    """Install fake distributions, each given as ``(dist_name, {backend: value})``."""

    def install(*distributions: tuple[str, Mapping[str, str]]) -> None:
        installed: list[EntryPoint] = []
        for dist_name, backends in distributions:
            info = tmp_path / "site" / f"{dist_name}-{uuid.uuid4().hex}.dist-info"
            info.mkdir(parents=True)
            (info / "METADATA").write_text(f"Name: {dist_name}\n", encoding="utf-8")
            lines = [f"[{registry.ENTRY_POINT_GROUP}]"]
            lines += [f"{name} = {value}" for name, value in backends.items()]
            lines += ["[qdash.calibtasks]", f"unrelated = {ADAPTERS}"]
            (info / "entry_points.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
            installed.extend(PathDistribution(info).entry_points)
        monkeypatch.setattr(registry, "entry_points", _fake_entry_points(installed))

    return install


WriteBackendYaml = Callable[[Mapping[str, Mapping[str, Any]]], None]


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Start each test with no registrations or ``plugins.yaml``, and only workspace plugins."""
    monkeypatch.setattr(registry, "_registered", {})
    monkeypatch.setattr(registry, "entry_points", _fake_entry_points([]))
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


def test_missing_backend_yaml_falls_back_to_entry_points_and_registrations() -> None:
    assert available_backends() == ("qubex", "qubex_emulator")

    register_backend("in_process", CustomBackend)

    assert available_backends() == ("in_process", "qubex", "qubex_emulator")
    assert isinstance(create_backend("in_process", {}), CustomBackend)


def test_core_builds_in_no_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "entry_points", lambda *, group: [])

    assert available_backends() == ()
    assert not hasattr(registry, "_DEFAULT_ADAPTER_SPECS")
    with pytest.raises(ValueError, match="Unsupported BACKEND: 'qubex_emulator'"):
        create_backend("qubex_emulator", {})


def test_creates_qubex_emulator_backend_from_its_entry_point() -> None:
    backend = create_backend("qubex_emulator", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, QubexEmulatorBackend)
    assert backend.config == {"chip_id": "chip-1"}


def test_creates_qubex_backend_from_its_entry_point_with_mux_mapping(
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

    assert available_backends() == ("qubex", "qubex_emulator")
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

    assert available_backends() == ("qubex", "qubex_emulator")
    assert isinstance(qubex, MuxAwareBackend)
    assert qubex.mux_mapping is mapping
    assert isinstance(emulator, QubexEmulatorBackend)
    assert emulator.config == {"chip_id": "chip-1"}


def test_repository_backend_yaml_names_no_adapter_for_plugin_backends() -> None:
    backends = yaml.safe_load(REPO_PLUGINS_YAML.read_text(encoding="utf-8"))["backends"]

    # qubex and qubex_emulator come from their plugins' entry points.
    assert "adapter" not in backends["qubex"]
    assert "adapter" not in backends["qubex_emulator"]


def test_workspace_plugins_provide_the_qubex_backend_entry_points() -> None:
    assert sorted(
        (entry_point.name, entry_point.value, entry_point.dist.name if entry_point.dist else None)
        for entry_point in PLUGIN_ENTRY_POINTS
    ) == [
        ("qubex", "qdash_qubex.backend:QubexBackend", "qdash-qubex"),
        (
            "qubex_emulator",
            "qdash_qubex_emulator.backend:QubexEmulatorBackend",
            "qdash-qubex-emulator",
        ),
    ]
    assert registry.backend_class("qubex") is QubexBackend
    assert registry.backend_class("qubex_emulator") is QubexEmulatorBackend


@pytest.mark.parametrize("name", ["qubex", "qubex_emulator"])
def test_adapter_replaces_default_source(write_backend_yaml: WriteBackendYaml, name: str) -> None:
    write_backend_yaml({name: {"adapter": f"{ADAPTERS}:CustomBackend"}})

    backend = create_backend(name, {"chip_id": "chip-1"})

    assert isinstance(backend, CustomBackend)
    assert available_backends() == ("qubex", "qubex_emulator")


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

    assert available_backends() == ("qubex", "qubex_emulator")
    with pytest.raises(ValueError, match="Unsupported BACKEND: 'tasks_only'"):
        create_backend("tasks_only", {})


def test_loads_backend_subclass_from_adapter(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"custom": {"adapter": f"{ADAPTERS}:CustomBackend"}})

    backend = create_backend("custom", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, CustomBackend)
    assert backend.config == {"chip_id": "chip-1"}
    assert available_backends() == ("custom", "qubex", "qubex_emulator")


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
        assert available_backends() == ("lazy", "qubex", "qubex_emulator")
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

    assert available_backends() == ("broken", "qubex", "qubex_emulator")
    assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
    with pytest.raises(ImportError, match="'broken' could not be imported"):
        create_backend("broken", {})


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


def test_register_backend_replaces_the_qubex_emulator_entry_point() -> None:
    register_backend("qubex_emulator", CustomBackend)

    assert isinstance(create_backend("qubex_emulator", {}), CustomBackend)


def test_register_backend_replaces_the_qubex_entry_point() -> None:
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
    assert available_backends() == ("qubex", "qubex_emulator")


def test_backends_are_listed_in_name_order(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml(
        {
            "zeta": {"adapter": f"{ADAPTERS}:CustomBackend"},
            "alpha": {"adapter": f"{ADAPTERS}:make_custom"},
        }
    )
    register_backend("mid", CustomBackend)

    assert available_backends() == ("alpha", "mid", "qubex", "qubex_emulator", "zeta")


def test_unknown_backend_error_lists_available_backends(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"from_yaml": {"adapter": f"{ADAPTERS}:CustomBackend"}})
    register_backend("in_process", CustomBackend)

    with pytest.raises(ValueError, match="Unsupported BACKEND: 'missing'") as exc_info:
        create_backend("missing", {})

    assert str(exc_info.value).endswith(
        "Available backends: 'from_yaml', 'in_process', 'qubex', 'qubex_emulator'."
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
    assert backend.config["note_path"] == f"{config.calib_data_path}/calib_note/manager-1.json"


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

    assert available_backends() == tuple(sorted([*names, "from_yaml", "qubex", "qubex_emulator"]))


def test_entry_point_group_matches_the_task_entry_point_naming() -> None:
    assert registry.ENTRY_POINT_GROUP == "qdash.backends"


def test_entry_point_backend_is_discovered_and_built(
    install_entry_points: InstallEntryPoints,
) -> None:
    install_entry_points(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    mapping = MagicMock()

    backend = create_backend("plugin", {"chip_id": "chip-1"}, mux_mapping=mapping)

    assert available_backends() == ("plugin", "qubex", "qubex_emulator")
    assert isinstance(backend, MuxAwareBackend)
    assert backend.mux_mapping is mapping
    assert registry.backend_class("plugin") is MuxAwareBackend


def test_entry_point_factory_reports_base_backend_class(
    install_entry_points: InstallEntryPoints,
) -> None:
    install_entry_points(("my-lab", {"plugin": f"{ADAPTERS}:make_custom"}))

    backend = create_backend("plugin", {})

    assert registry.backend_class("plugin") is BaseBackend
    assert isinstance(backend, CustomBackend)
    assert backend.config == {"from_factory": True}


def test_entry_point_module_is_imported_only_when_selected(
    install_entry_points: InstallEntryPoints, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = f"qdash_lazy_entry_point_{uuid.uuid4().hex}"
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / f"{module}.py").write_text(
        "from qdash_qubex_emulator.backend import QubexEmulatorBackend\n\n\n"
        "class LazyBackend(QubexEmulatorBackend):\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(plugin_dir))
    install_entry_points(("my-lab", {"lazy": f"{module}:LazyBackend"}))

    try:
        assert available_backends() == ("lazy", "qubex", "qubex_emulator")
        assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
        assert module not in sys.modules

        assert registry.backend_class("lazy").__name__ == "LazyBackend"
        assert module in sys.modules
    finally:
        sys.modules.pop(module, None)


def test_unimportable_entry_point_names_its_origin(
    install_entry_points: InstallEntryPoints,
) -> None:
    install_entry_points(("my-lab", {"broken": "qdash_missing_entry_point:Backend"}))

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
def test_entry_point_contract_errors_name_the_distribution(
    install_entry_points: InstallEntryPoints, attribute: str, message: str
) -> None:
    install_entry_points(("my-lab", {"plugin": f"{ADAPTERS}:{attribute}"}))

    with pytest.raises(BackendRegistrationError, match=message) as exc_info:
        create_backend("plugin", {})

    assert FROM_MY_LAB in str(exc_info.value)


def test_backend_yaml_adapter_overrides_entry_point(
    install_entry_points: InstallEntryPoints, write_backend_yaml: WriteBackendYaml
) -> None:
    install_entry_points(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    write_backend_yaml({"plugin": {"adapter": f"{ADAPTERS}:make_custom"}})

    backend = create_backend("plugin", {})

    assert type(backend) is CustomBackend
    assert backend.config == {"from_factory": True}
    assert available_backends() == ("plugin", "qubex", "qubex_emulator")


def test_backend_yaml_entry_without_adapter_keeps_entry_point(
    install_entry_points: InstallEntryPoints, write_backend_yaml: WriteBackendYaml
) -> None:
    install_entry_points(("my-lab", {"plugin": f"{ADAPTERS}:CustomBackend"}))
    write_backend_yaml({"plugin": {"options": {"nshots": 10}}})

    assert isinstance(create_backend("plugin", {}), CustomBackend)


def test_register_backend_overrides_entry_point(install_entry_points: InstallEntryPoints) -> None:
    install_entry_points(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    sentinel = CustomBackend({"registered": True})
    register_backend("plugin", lambda config: sentinel)

    assert create_backend("plugin", {}) is sentinel


@pytest.mark.parametrize("value", ["my_lab.backend", "my_lab.backend:", "my-lab:Backend"])
def test_rejects_malformed_entry_point_value(
    install_entry_points: InstallEntryPoints, value: str
) -> None:
    install_entry_points(("my-lab", {"plugin": value}))

    with pytest.raises(BackendRegistrationError, match="is malformed") as exc_info:
        available_backends()

    assert FROM_MY_LAB in str(exc_info.value)


@pytest.mark.parametrize("name", ["Plugin", "my-plugin", "_plugin"])
def test_rejects_invalid_entry_point_names(
    install_entry_points: InstallEntryPoints, name: str
) -> None:
    install_entry_points(("my-lab", {name: f"{ADAPTERS}:CustomBackend"}))

    with pytest.raises(BackendRegistrationError, match="Invalid backend name") as exc_info:
        available_backends()

    assert FROM_MY_LAB in str(exc_info.value)


def test_second_entry_point_cannot_claim_qubex_emulator(
    install_entry_points: InstallEntryPoints,
) -> None:
    install_entry_points(("rogue", {"qubex_emulator": f"{ADAPTERS}:CustomBackend"}))

    with pytest.raises(BackendRegistrationError, match="'qubex_emulator' is claimed by several"):
        available_backends()


def test_second_entry_point_cannot_claim_qubex(install_entry_points: InstallEntryPoints) -> None:
    install_entry_points(("rogue", {"qubex": f"{ADAPTERS}:CustomBackend"}))

    with pytest.raises(BackendRegistrationError, match="'qubex' is claimed by several") as exc_info:
        available_backends()

    assert "from distribution 'qdash-qubex'" in str(exc_info.value)
    assert "from distribution 'rogue'" in str(exc_info.value)


def test_duplicate_entry_points_are_rejected(install_entry_points: InstallEntryPoints) -> None:
    install_entry_points(
        ("lab-a", {"plugin": f"{ADAPTERS}:CustomBackend"}),
        ("lab-b", {"plugin": f"{ADAPTERS}:make_custom"}),
    )

    with pytest.raises(BackendRegistrationError, match="claimed by several") as exc_info:
        create_backend("qubex_emulator", {})

    assert "from distribution 'lab-a'" in str(exc_info.value)
    assert "from distribution 'lab-b'" in str(exc_info.value)
