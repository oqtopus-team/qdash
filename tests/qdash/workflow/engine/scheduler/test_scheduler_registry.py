"""The ``qdash.schedulers`` registry discovers, validates and resolves scheduler plugins."""

from __future__ import annotations

import importlib
import sys
import uuid
from collections.abc import Callable
from importlib.metadata import EntryPoint, PathDistribution
from types import ModuleType
from typing import TYPE_CHECKING

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    OneQubitScheduleInput,
    OneQubitSchedulerPlugin,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    SchedulePlan,
    TwoQubitScheduleInput,
    TwoQubitSchedulerPlugin,
)
from qdash.workflow.engine.scheduler import registry
from qdash.workflow.engine.scheduler.registry import (
    SchedulerRegistrationError,
    available_scheduler_plugins,
    get_scheduler_plugin,
    register_scheduler_plugin,
    resolve_one_qubit_scheduler_plugin,
    resolve_two_qubit_scheduler_plugin,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

PLUGINS = "qdash_test_scheduler_plugins"


class LabOneQubit:
    name = "lab-1q"

    def plan(self, request: OneQubitScheduleInput) -> SchedulePlan:
        return SchedulePlan(rounds=tuple((qid,) for qid in request.qids))


class LabTwoQubit:
    name = "lab-2q"

    def plan(self, request: TwoQubitScheduleInput) -> SchedulePlan:
        return SchedulePlan(rounds=(request.pairs,))


class WideTwoQubitInput(TwoQubitScheduleInput):
    """A request type a plugin may narrow to; still a 2-qubit request."""


class WideTwoQubit:
    name = "wide-2q"

    def plan(self, request: WideTwoQubitInput) -> SchedulePlan:
        return SchedulePlan(rounds=(request.pairs,))


def make_wide_two_qubit() -> WideTwoQubit:
    return WideTwoQubit()


class UnannotatedTwoQubit(ResourceConflictTwoQubitScheduler):
    name = "unannotated-2q"

    @override
    def plan(self, request):
        return super().plan(request)


# Plugins in a module that imports the SDK request types only for type checking, so their
# postponed annotations name types the module does not hold at run time.
POSTPONED_PLUGINS = """
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qdash.plugin_sdk import OneQubitScheduleInput, SchedulePlan, TwoQubitScheduleInput


class PostponedOneQubit:
    name = "postponed-1q"

    def plan(self, request: OneQubitScheduleInput) -> SchedulePlan:
        raise NotImplementedError


class PostponedTwoQubit:
    name = "postponed-2q"

    def plan(self, request: TwoQubitScheduleInput) -> SchedulePlan:
        raise NotImplementedError
"""


class NeedsArguments:
    def __init__(self, strategy: str) -> None:
        self.strategy = strategy


InstallEntryPoints = Callable[..., None]


def _fake_entry_points(installed: list[EntryPoint]) -> Callable[..., list[EntryPoint]]:
    def select(*, group: str) -> list[EntryPoint]:
        return [entry_point for entry_point in installed if entry_point.group == group]

    return select


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test with no registrations, no entry points and a test plugin module."""
    monkeypatch.setattr(registry, "_registered", {})
    monkeypatch.setattr(registry, "entry_points", _fake_entry_points([]))
    module = ModuleType(PLUGINS)
    module.LabOneQubit = LabOneQubit  # ty: ignore[missing-attribute]
    module.lab_two_qubit = LabTwoQubit()  # ty: ignore[missing-attribute]
    module.NeedsArguments = NeedsArguments  # ty: ignore[missing-attribute]
    monkeypatch.setitem(sys.modules, PLUGINS, module)


@pytest.fixture
def install_entry_points(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> InstallEntryPoints:
    """Install fake distributions, each given as ``(dist_name, {plugin: value})``."""

    def install(*distributions: tuple[str, Mapping[str, str]]) -> None:
        installed: list[EntryPoint] = []
        for dist_name, plugins in distributions:
            info = tmp_path / "site" / f"{dist_name}-{uuid.uuid4().hex}.dist-info"
            info.mkdir(parents=True)
            (info / "METADATA").write_text(f"Name: {dist_name}\n", encoding="utf-8")
            lines = [f"[{registry.ENTRY_POINT_GROUP}]"]
            lines += [f"{name} = {value}" for name, value in plugins.items()]
            (info / "entry_points.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
            installed.extend(PathDistribution(info).entry_points)
        monkeypatch.setattr(registry, "entry_points", _fake_entry_points(installed))

    return install


def _use_backend(monkeypatch: pytest.MonkeyPatch, backend: type[BaseBackend]) -> None:
    monkeypatch.setattr(registry, "backend_class", lambda name=None: backend)


def test_built_in_plugins_are_the_generic_ir_schedulers() -> None:
    assert available_scheduler_plugins() == ("resource-conflict-1q", "resource-conflict-2q")
    assert isinstance(
        get_scheduler_plugin("resource-conflict-1q"), ResourceConflictOneQubitScheduler
    )
    assert isinstance(
        get_scheduler_plugin("resource-conflict-2q"), ResourceConflictTwoQubitScheduler
    )


def test_entry_points_are_listed_without_importing_them(
    install_entry_points: InstallEntryPoints,
) -> None:
    install_entry_points(("my-lab", {"lazy-1q": "qdash_missing_scheduler_module:Plugin"}))

    assert available_scheduler_plugins() == (
        "resource-conflict-1q",
        "resource-conflict-2q",
        "lazy-1q",
    )
    assert "qdash_missing_scheduler_module" not in sys.modules
    with pytest.raises(ImportError, match="from distribution 'my-lab'"):
        get_scheduler_plugin("lazy-1q")


def test_entry_points_load_classes_and_instances(install_entry_points: InstallEntryPoints) -> None:
    install_entry_points(
        ("my-lab", {"lab-1q": f"{PLUGINS}:LabOneQubit", "lab-2q": f"{PLUGINS}:lab_two_qubit"})
    )

    assert isinstance(get_scheduler_plugin("lab-1q"), LabOneQubit)
    assert get_scheduler_plugin("lab-2q") is sys.modules[PLUGINS].lab_two_qubit


@pytest.mark.parametrize(
    ("plugins", "message"),
    [
        ({"resource-conflict-1q": f"{PLUGINS}:LabOneQubit"}, "is built in"),
        ({"Bad Name": f"{PLUGINS}:LabOneQubit"}, "Invalid scheduler plugin name"),
        ({"lab-1q": "not an adapter"}, "is malformed"),
    ],
)
def test_invalid_entry_points_name_their_distribution(
    install_entry_points: InstallEntryPoints, plugins: Mapping[str, str], message: str
) -> None:
    install_entry_points(("my-lab", plugins))

    with pytest.raises(SchedulerRegistrationError, match=message) as excinfo:
        available_scheduler_plugins()
    assert "'my-lab'" in str(excinfo.value)


def test_two_distributions_cannot_claim_one_name(install_entry_points: InstallEntryPoints) -> None:
    install_entry_points(
        ("lab-a", {"lab-1q": f"{PLUGINS}:LabOneQubit"}),
        ("lab-b", {"lab-1q": f"{PLUGINS}:LabOneQubit"}),
    )

    with pytest.raises(SchedulerRegistrationError, match="several entry points") as excinfo:
        available_scheduler_plugins()
    assert "'lab-a'" in str(excinfo.value)
    assert "'lab-b'" in str(excinfo.value)


def test_entry_point_targets_are_validated_when_loaded(
    install_entry_points: InstallEntryPoints,
) -> None:
    install_entry_points(
        (
            "my-lab",
            {"needs-args": f"{PLUGINS}:NeedsArguments", "missing": f"{PLUGINS}:Missing"},
        )
    )

    with pytest.raises(SchedulerRegistrationError, match="cannot be built without arguments"):
        get_scheduler_plugin("needs-args")
    with pytest.raises(SchedulerRegistrationError, match="has no attribute 'Missing'"):
        get_scheduler_plugin("missing")


def test_registration_replaces_an_entry_point(install_entry_points: InstallEntryPoints) -> None:
    install_entry_points(("my-lab", {"lab-1q": f"{PLUGINS}:LabOneQubit"}))
    replacement = LabOneQubit()

    register_scheduler_plugin("lab-1q", replacement)

    assert get_scheduler_plugin("lab-1q") is replacement


def test_registration_rules() -> None:
    register_scheduler_plugin("lab-1q", LabOneQubit)

    with pytest.raises(SchedulerRegistrationError, match="already registered"):
        register_scheduler_plugin("lab-1q", LabOneQubit)
    register_scheduler_plugin("lab-1q", LabOneQubit(), overwrite=True)
    with pytest.raises(SchedulerRegistrationError, match="is built in"):
        register_scheduler_plugin("resource-conflict-2q", LabTwoQubit())
    with pytest.raises(SchedulerRegistrationError, match="is not a scheduler plugin"):
        register_scheduler_plugin("broken", object())  # ty: ignore[invalid-argument-type]


def test_unknown_plugin_lists_the_available_ones() -> None:
    with pytest.raises(ValueError, match="Available scheduler plugins: 'resource-conflict-1q'"):
        get_scheduler_plugin("nope")


def test_resolution_defaults_to_the_generic_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_backend(monkeypatch, BaseBackend)

    assert isinstance(resolve_one_qubit_scheduler_plugin("any"), ResourceConflictOneQubitScheduler)
    assert isinstance(resolve_two_qubit_scheduler_plugin("any"), ResourceConflictTwoQubitScheduler)


def test_backend_default_wins_over_the_generic_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    one, two = LabOneQubit(), LabTwoQubit()

    class LabBackend(BaseBackend):
        @override
        @classmethod
        def default_one_qubit_scheduler_plugin(cls) -> OneQubitSchedulerPlugin:
            return one

        @override
        @classmethod
        def default_two_qubit_scheduler_plugin(cls) -> TwoQubitSchedulerPlugin:
            return two

    _use_backend(monkeypatch, LabBackend)

    assert resolve_one_qubit_scheduler_plugin("lab") is one
    assert resolve_two_qubit_scheduler_plugin("lab") is two
    register_scheduler_plugin("explicit-1q", LabOneQubit)
    assert isinstance(resolve_one_qubit_scheduler_plugin("lab", "explicit-1q"), LabOneQubit)
    assert isinstance(
        resolve_two_qubit_scheduler_plugin("lab", "resource-conflict-2q"),
        ResourceConflictTwoQubitScheduler,
    )


def test_resolution_rejects_a_plugin_of_the_other_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_backend(monkeypatch, BaseBackend)

    with pytest.raises(SchedulerRegistrationError, match="plans TwoQubitScheduleInput"):
        resolve_one_qubit_scheduler_plugin("any", "resource-conflict-2q")
    with pytest.raises(SchedulerRegistrationError, match="plans OneQubitScheduleInput"):
        resolve_two_qubit_scheduler_plugin("any", "resource-conflict-1q")


@pytest.fixture
def postponed_plugins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Import :data:`POSTPONED_PLUGINS` as a real module file."""
    name = f"qdash_test_postponed_{uuid.uuid4().hex}"
    (tmp_path / f"{name}.py").write_text(POSTPONED_PLUGINS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    module = importlib.import_module(name)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def test_postponed_annotations_with_type_checking_imports_are_checked(
    monkeypatch: pytest.MonkeyPatch, postponed_plugins: ModuleType
) -> None:
    _use_backend(monkeypatch, BaseBackend)
    register_scheduler_plugin("postponed-1q", postponed_plugins.PostponedOneQubit)
    register_scheduler_plugin("postponed-2q", postponed_plugins.PostponedTwoQubit)

    with pytest.raises(SchedulerRegistrationError, match="plans TwoQubitScheduleInput"):
        resolve_one_qubit_scheduler_plugin("any", "postponed-2q")
    with pytest.raises(SchedulerRegistrationError, match="plans OneQubitScheduleInput"):
        resolve_two_qubit_scheduler_plugin("any", "postponed-1q")
    assert resolve_one_qubit_scheduler_plugin("any", "postponed-1q").name == "postponed-1q"


def test_a_subclass_of_the_other_request_type_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_backend(monkeypatch, BaseBackend)
    # A narrowed request type is not structurally a TwoQubitSchedulerPlugin, but QDash still
    # recognizes its kind.
    register_scheduler_plugin("wide-2q", make_wide_two_qubit)  # ty: ignore[invalid-argument-type]

    with pytest.raises(SchedulerRegistrationError, match="plans TwoQubitScheduleInput"):
        resolve_one_qubit_scheduler_plugin("any", "wide-2q")
    assert isinstance(resolve_two_qubit_scheduler_plugin("any", "wide-2q"), WideTwoQubit)


def test_an_unannotated_override_keeps_the_kind_of_its_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_backend(monkeypatch, BaseBackend)
    register_scheduler_plugin("unannotated-2q", UnannotatedTwoQubit)

    with pytest.raises(SchedulerRegistrationError, match="plans TwoQubitScheduleInput"):
        resolve_one_qubit_scheduler_plugin("any", "unannotated-2q")


def test_a_wrong_kind_entry_point_names_its_distribution(
    monkeypatch: pytest.MonkeyPatch, install_entry_points: InstallEntryPoints
) -> None:
    _use_backend(monkeypatch, BaseBackend)
    install_entry_points(("my-lab", {"lab-2q": f"{PLUGINS}:lab_two_qubit"}))

    with pytest.raises(SchedulerRegistrationError, match="plans TwoQubitScheduleInput") as excinfo:
        resolve_one_qubit_scheduler_plugin("any", "lab-2q")
    assert "from distribution 'my-lab'" in str(excinfo.value)
