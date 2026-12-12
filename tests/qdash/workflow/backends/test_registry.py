"""Tests for the contract-validated backend registry and ``backend.yaml`` adapters."""

import sys
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from typing_extensions import override

from qdash.common.config.backend import clear_cache as clear_backend_config_cache
from qdash.common.config.loader import ConfigLoader
from qdash.workflow import backends as backend_pkg
from qdash.workflow.backends import registry
from qdash.workflow.backends.base import BaseBackend
from qdash.workflow.backends.factory import create_backend, create_backend_for_execution
from qdash.workflow.backends.fake import FakeBackend
from qdash.workflow.backends.qubex import QubexBackend
from qdash.workflow.backends.registry import (
    BackendRegistrationError,
    available_backends,
    parse_adapter,
    register_backend,
)
from qdash.workflow.engine.config import CalibConfig

ADAPTERS = "qdash_test_backend_adapters"
REPO_BACKEND_YAML = Path(__file__).resolve().parents[4] / "config" / "app" / "backend.yaml"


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
    def prepare_for_execution(self, config: CalibConfig, task_manager_id: str) -> None:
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


WriteBackendYaml = Callable[[Mapping[str, Mapping[str, Any]]], None]


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Start each test with no registrations and no ``backend.yaml``."""
    monkeypatch.setattr(registry, "_registered", {})
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    ConfigLoader.clear_cache()
    clear_backend_config_cache()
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
    clear_backend_config_cache()


@pytest.fixture
def write_backend_yaml(tmp_path: Path) -> WriteBackendYaml:
    def write(backends: Mapping[str, Mapping[str, Any]]) -> None:
        path = tmp_path / "config" / "app" / "backend.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"default_backend": "qubex", "backends": {k: dict(v) for k, v in backends.items()}}
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        ConfigLoader.clear_cache()
        clear_backend_config_cache()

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


def test_missing_backend_yaml_falls_back_to_builtins_and_registrations() -> None:
    assert available_backends() == ("qubex", "fake")

    register_backend("in_process", CustomBackend)

    assert available_backends() == ("qubex", "fake", "in_process")
    assert isinstance(create_backend("in_process", {}), CustomBackend)


def test_creates_builtin_fake_backend() -> None:
    backend = create_backend("fake", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, FakeBackend)
    assert backend.config == {"chip_id": "chip-1"}


def test_creates_builtin_qubex_backend_with_mux_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("qdash.workflow.backends.qubex.QubexBackend", MuxAwareBackend)
    mapping = MagicMock()
    config = {"chip_id": "chip-1"}

    backend = create_backend("qubex", config, mux_mapping=mapping)

    assert isinstance(backend, MuxAwareBackend)
    assert backend.config == config
    assert backend.mux_mapping is mapping


def test_builtin_entries_without_adapter_are_accepted(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"qubex": {"description": "hw"}, "fake": {"tasks": {"One": ["CheckT1"]}}})

    assert available_backends() == ("qubex", "fake")
    assert isinstance(create_backend("fake", {}), FakeBackend)


def test_builtin_backends_load_through_explicit_adapters(
    write_backend_yaml: WriteBackendYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.workflow.backends.qubex.QubexBackend", MuxAwareBackend)
    write_backend_yaml(
        {
            "qubex": {"adapter": "qdash.workflow.backends.qubex:QubexBackend"},
            "fake": {"adapter": "qdash.workflow.backends.fake:FakeBackend"},
        }
    )
    mapping = MagicMock()

    qubex = create_backend("qubex", {"chip_id": "chip-1"}, mux_mapping=mapping)
    fake = create_backend("fake", {"chip_id": "chip-1"}, mux_mapping=mapping)

    assert available_backends() == ("qubex", "fake")
    assert isinstance(qubex, MuxAwareBackend)
    assert qubex.mux_mapping is mapping
    assert isinstance(fake, FakeBackend)
    assert fake.config == {"chip_id": "chip-1"}


def test_repository_backend_yaml_declares_the_default_adapters() -> None:
    backends = yaml.safe_load(REPO_BACKEND_YAML.read_text(encoding="utf-8"))["backends"]

    assert {name: backends[name]["adapter"] for name in ("qubex", "fake")} == dict(
        registry._DEFAULT_ADAPTER_SPECS
    )


def test_default_adapters_point_at_the_builtin_classes() -> None:
    targets = {
        name: parse_adapter(name, adapter).load()
        for name, adapter in registry._DEFAULT_ADAPTER_SPECS.items()
    }

    assert targets == {"qubex": QubexBackend, "fake": FakeBackend}


@pytest.mark.parametrize("name", ["qubex", "fake"])
def test_adapter_replaces_builtin_default(write_backend_yaml: WriteBackendYaml, name: str) -> None:
    write_backend_yaml({name: {"adapter": f"{ADAPTERS}:CustomBackend"}})

    backend = create_backend(name, {"chip_id": "chip-1"})

    assert isinstance(backend, CustomBackend)
    assert available_backends() == ("qubex", "fake")


@pytest.mark.parametrize("name", ["qubex", "fake"])
def test_builtin_adapter_is_contract_checked(
    write_backend_yaml: WriteBackendYaml, name: str
) -> None:
    write_backend_yaml({name: {"adapter": f"{ADAPTERS}:NotABackend"}})

    with pytest.raises(BackendRegistrationError, match="is not a BaseBackend subclass"):
        create_backend(name, {})


def test_missing_qubex_import_keeps_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry makes the import of the qubex backend module raise ImportError.
    monkeypatch.setitem(sys.modules, "qdash.workflow.backends.qubex", None)

    with pytest.raises(
        ImportError, match=r"QubexBackend is not available\. Did you install qubex\?"
    ):
        create_backend("qubex", {})


def test_qubex_construction_import_error_keeps_install_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("qdash.workflow.backends.qubex.QubexBackend", ImportFailingBackend)

    with pytest.raises(ImportError, match="Did you install qubex") as exc_info:
        create_backend("qubex", {})

    assert str(exc_info.value.__cause__) == "hardware_sdk"


def test_custom_construction_import_error_is_not_rewritten(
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

    assert available_backends() == ("qubex", "fake")
    with pytest.raises(ValueError, match="Unsupported BACKEND: 'tasks_only'"):
        create_backend("tasks_only", {})


def test_loads_backend_subclass_from_adapter(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml({"custom": {"adapter": f"{ADAPTERS}:CustomBackend"}})

    backend = create_backend("custom", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, CustomBackend)
    assert backend.config == {"chip_id": "chip-1"}
    assert available_backends() == ("qubex", "fake", "custom")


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
        "from qdash.workflow.backends.fake import FakeBackend\n\n\n"
        "def make(config):\n    return FakeBackend(config)\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(plugin_dir))
    write_backend_yaml({"lazy": {"adapter": f"{module}:make"}})

    try:
        assert available_backends() == ("qubex", "fake", "lazy")
        assert isinstance(create_backend("fake", {}), FakeBackend)
        assert module not in sys.modules

        assert isinstance(create_backend("lazy", {}), FakeBackend)
        assert module in sys.modules
    finally:
        sys.modules.pop(module, None)


def test_unimportable_adapter_affects_only_its_backend(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"broken": {"adapter": "qdash_missing_adapter_module:Backend"}})

    assert available_backends() == ("qubex", "fake", "broken")
    assert isinstance(create_backend("fake", {}), FakeBackend)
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


@pytest.mark.parametrize("name", ["qubex", "fake"])
def test_register_backend_cannot_replace_builtin_backends(name: str) -> None:
    with pytest.raises(BackendRegistrationError, match="is built in"):
        register_backend(name, CustomBackend, overwrite=True)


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
    assert available_backends() == ("qubex", "fake")


def test_backends_are_listed_in_name_order(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml(
        {
            "zeta": {"adapter": f"{ADAPTERS}:CustomBackend"},
            "alpha": {"adapter": f"{ADAPTERS}:make_custom"},
        }
    )
    register_backend("mid", CustomBackend)

    assert available_backends() == ("qubex", "fake", "alpha", "mid", "zeta")


def test_unknown_backend_error_lists_available_backends(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"from_yaml": {"adapter": f"{ADAPTERS}:CustomBackend"}})
    register_backend("in_process", CustomBackend)

    with pytest.raises(ValueError, match="Unsupported BACKEND: 'missing'") as exc_info:
        create_backend("missing", {})

    assert str(exc_info.value).endswith(
        "Available backends: 'qubex', 'fake', 'from_yaml', 'in_process'."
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

    assert available_backends() == ("qubex", "fake", *sorted([*names, "from_yaml"]))
