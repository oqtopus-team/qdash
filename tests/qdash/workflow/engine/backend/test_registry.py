"""Tests for the contract-validated backend registry and plugin discovery."""

import sys
import threading
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.workflow.engine import backend as backend_pkg
from qdash.workflow.engine.backend import registry
from qdash.workflow.engine.backend.base import BaseBackend
from qdash.workflow.engine.backend.factory import create_backend, create_backend_for_execution
from qdash.workflow.engine.backend.fake import FakeBackend
from qdash.workflow.engine.backend.registry import (
    BACKEND_ENTRY_POINT_GROUP,
    BackendRegistrationError,
    available_backends,
    register_backend,
)
from qdash.workflow.engine.config import CalibConfig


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


@dataclass(frozen=True)
class _EntryPoint:
    """The part of ``importlib.metadata.EntryPoint`` the registry reads."""

    name: str
    target: object
    value: str = "plugin.module:target"
    group: str = BACKEND_ENTRY_POINT_GROUP

    def load(self) -> object:
        if isinstance(self.target, BaseException):
            raise self.target
        return self.target


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_registered", {})
    _install_entry_points(monkeypatch, [])


def _install_entry_points(monkeypatch: pytest.MonkeyPatch, eps: list[_EntryPoint]) -> MagicMock:
    def fake_entry_points(*, group: str) -> Iterator[_EntryPoint]:
        assert group == BACKEND_ENTRY_POINT_GROUP
        return iter(eps)

    spy = MagicMock(side_effect=fake_entry_points)
    monkeypatch.setattr(registry, "entry_points", spy)
    return spy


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
    assert backend_pkg.BACKEND_ENTRY_POINT_GROUP == "qdash.backends"
    assert backend_pkg.available_backends is available_backends
    assert backend_pkg.register_backend is register_backend
    assert backend_pkg.BackendRegistrationError is BackendRegistrationError
    assert issubclass(BackendRegistrationError, ValueError)


def test_builtin_backends_are_available_without_plugins() -> None:
    assert available_backends() == ("qubex", "fake")


def test_creates_builtin_fake_backend() -> None:
    backend = create_backend("fake", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, FakeBackend)
    assert backend.config == {"chip_id": "chip-1"}


def test_creates_builtin_qubex_backend_with_mux_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    qubex_cls = MagicMock(return_value=MagicMock(spec=BaseBackend))
    monkeypatch.setattr("qdash.workflow.engine.backend.qubex.QubexBackend", qubex_cls)
    mapping = MagicMock()
    config = {"chip_id": "chip-1"}

    assert create_backend("qubex", config, mux_mapping=mapping) is qubex_cls.return_value

    qubex_cls.assert_called_once_with(config, mux_mapping=mapping)


def test_loads_backend_subclass_from_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_entry_points(monkeypatch, [_EntryPoint("custom", CustomBackend)])

    backend = create_backend("custom", {"chip_id": "chip-1"}, mux_mapping=MagicMock())

    assert isinstance(backend, CustomBackend)
    assert backend.config == {"chip_id": "chip-1"}
    assert available_backends() == ("qubex", "fake", "custom")


def test_loads_factory_callable_from_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    def factory(config: Mapping[str, Any]) -> BaseBackend:
        return CustomBackend({**config, "from_factory": True})

    _install_entry_points(monkeypatch, [_EntryPoint("via_factory", factory)])

    backend = create_backend("via_factory", {"chip_id": "chip-1"})

    assert isinstance(backend, CustomBackend)
    assert backend.config == {"chip_id": "chip-1", "from_factory": True}


def test_entry_points_are_not_imported_until_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = _EntryPoint("broken", ModuleNotFoundError("plugin_missing"))
    _install_entry_points(monkeypatch, [broken])

    assert available_backends() == ("qubex", "fake", "broken")
    assert isinstance(create_backend("fake", {}), FakeBackend)
    with pytest.raises(ImportError, match="'broken' could not be imported"):
        create_backend("broken", {})


def test_plugins_are_listed_in_name_order(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_entry_points(
        monkeypatch, [_EntryPoint("zeta", CustomBackend), _EntryPoint("alpha", CustomBackend)]
    )
    register_backend("mid", CustomBackend)

    assert available_backends() == ("qubex", "fake", "alpha", "mid", "zeta")


@pytest.mark.parametrize(
    ("target", "message"),
    [
        (NotABackend, "is not a BaseBackend subclass"),
        (AbstractCustomBackend, "is abstract"),
        (BaseBackend, "is abstract"),
        ("plugin.module:target", "neither a BaseBackend subclass nor a callable"),
    ],
)
def test_rejects_entry_point_targets_that_break_the_contract(
    monkeypatch: pytest.MonkeyPatch, target: object, message: str
) -> None:
    _install_entry_points(monkeypatch, [_EntryPoint("bad", target)])

    with pytest.raises(BackendRegistrationError, match=message):
        create_backend("bad", {})


def test_rejects_factory_returning_non_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    def factory(config: Mapping[str, Any]) -> object:
        return NotABackend(config)

    _install_entry_points(monkeypatch, [_EntryPoint("bad_factory", factory)])

    with pytest.raises(BackendRegistrationError, match="returned NotABackend, not a BaseBackend"):
        create_backend("bad_factory", {})


@pytest.mark.parametrize("name", ["", " ", "My_Backend", "1backend", "my-backend", "my backend"])
def test_rejects_invalid_entry_point_names(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    _install_entry_points(monkeypatch, [_EntryPoint(name, CustomBackend)])

    with pytest.raises(BackendRegistrationError, match="Invalid backend name"):
        available_backends()


@pytest.mark.parametrize("name", ["", "Custom", "custom-backend", "_custom"])
def test_register_backend_rejects_invalid_names(name: str) -> None:
    with pytest.raises(BackendRegistrationError, match="Invalid backend name"):
        register_backend(name, CustomBackend)


def test_rejects_duplicate_entry_point_names(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_entry_points(
        monkeypatch,
        [
            _EntryPoint("custom", CustomBackend, value="first.module:Backend"),
            _EntryPoint("custom", CustomBackend, value="second.module:Backend"),
        ],
    )

    with pytest.raises(BackendRegistrationError, match=r"second\.module:Backend conflicts with"):
        create_backend("custom", {})


@pytest.mark.parametrize("name", ["qubex", "fake"])
def test_entry_points_cannot_hijack_builtin_backends(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    hijacker = MagicMock()
    _install_entry_points(monkeypatch, [_EntryPoint(name, hijacker)])

    with pytest.raises(BackendRegistrationError, match=f"conflicts with the built-in '{name}'"):
        create_backend(name, {})
    with pytest.raises(BackendRegistrationError, match="built-in"):
        available_backends()
    hijacker.assert_not_called()


@pytest.mark.parametrize("name", ["qubex", "fake"])
def test_register_backend_cannot_replace_builtin_backends(name: str) -> None:
    with pytest.raises(BackendRegistrationError, match="is built in"):
        register_backend(name, CustomBackend, overwrite=True)


def test_entry_point_conflicting_with_registered_backend_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_backend("custom", CustomBackend)
    _install_entry_points(monkeypatch, [_EntryPoint("custom", CustomBackend)])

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


def test_unknown_backend_error_lists_available_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_entry_points(monkeypatch, [_EntryPoint("from_ep", CustomBackend)])
    register_backend("in_process", CustomBackend)

    with pytest.raises(ValueError, match="Unsupported BACKEND: 'missing'") as exc_info:
        create_backend("missing", {})

    assert str(exc_info.value).endswith(
        "Available backends: 'qubex', 'fake', 'from_ep', 'in_process'."
    )
    assert not isinstance(exc_info.value, BackendRegistrationError)


def test_create_backend_for_execution_uses_plugin_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_entry_points(monkeypatch, [_EntryPoint("custom", CustomBackend)])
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
def test_concurrent_registration_and_discovery_do_not_race() -> None:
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

    assert available_backends() == ("qubex", "fake", *sorted(names))
