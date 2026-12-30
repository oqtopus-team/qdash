"""The scheduler registry discovers, validates and resolves scheduler plugins."""

from __future__ import annotations

import importlib
import sys
import uuid
from collections.abc import Callable, Iterator
from importlib.metadata import EntryPoints
from types import ModuleType
from typing import TYPE_CHECKING

import pytest
from typing_extensions import override

from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BaseBackend,
    IdentityTargetPlanner,
    OneQubitScheduleInput,
    OneQubitSchedulerPlugin,
    PluginSpec,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    SchedulePlan,
    SchedulerSpec,
    TargetPlan,
    TargetPlanRequest,
    TwoQubitScheduleInput,
    TwoQubitSchedulerPlugin,
)
from qdash.workflow.engine.scheduler import registry
from qdash.workflow.engine.scheduler.registry import (
    SchedulerRegistrationError,
    available_scheduler_plugins,
    get_scheduler_plugin,
    get_target_planner,
    list_target_planners,
    register_scheduler_plugin,
    register_target_planner,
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


class LabPlanner:
    name = "lab-planner"
    supported_kinds = frozenset({"one_qubit"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        return TargetPlan(tuple(reversed(request.candidate_targets)))


class MutableKindsPlanner:
    """A malformed planner: its kinds are a mutable set, not a frozenset."""

    name = "mutable-planner"

    def __init__(self) -> None:
        self.supported_kinds = {"one_qubit"}

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        return TargetPlan(request.candidate_targets)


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


InstallPlugins = Callable[..., None]


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start each test with no registrations, no plugins and a test scheduler module."""
    monkeypatch.setattr(registry, "_registered", {})
    monkeypatch.setattr(registry, "_registered_planners", {})
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    module = ModuleType(PLUGINS)
    module.LabOneQubit = LabOneQubit  # ty: ignore[missing-attribute]
    module.lab_two_qubit = LabTwoQubit()  # ty: ignore[missing-attribute]
    module.NeedsArguments = NeedsArguments  # ty: ignore[missing-attribute]
    module.LabPlanner = LabPlanner  # ty: ignore[missing-attribute]
    module.MutableKindsPlanner = MutableKindsPlanner  # ty: ignore[missing-attribute]
    monkeypatch.setitem(sys.modules, PLUGINS, module)
    yield
    clear_plugin_registry_cache()


@pytest.fixture
def install_plugins() -> InstallPlugins:
    """Register plugins, each given as ``(plugin_id, {scheduler: target})``."""

    def install(*plugins: tuple[str, Mapping[str, str]]) -> None:
        for plugin_id, schedulers in plugins:
            register_plugin(
                PluginSpec(
                    id=plugin_id,
                    name=plugin_id,
                    version="1",
                    sdk_api_version=PLUGIN_SDK_API_VERSION,
                    schedulers=tuple(
                        SchedulerSpec(name=name, target=target)
                        for name, target in schedulers.items()
                    ),
                )
            )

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


def test_scheduler_specs_are_listed_without_importing_them(
    install_plugins: InstallPlugins,
) -> None:
    install_plugins(("my-lab", {"lazy-1q": "qdash_missing_scheduler_module:Plugin"}))

    assert available_scheduler_plugins() == (
        "resource-conflict-1q",
        "resource-conflict-2q",
        "lazy-1q",
    )
    assert "qdash_missing_scheduler_module" not in sys.modules
    with pytest.raises(ImportError, match="plugin 'my-lab'"):
        get_scheduler_plugin("lazy-1q")


def test_scheduler_specs_load_classes_and_instances(install_plugins: InstallPlugins) -> None:
    install_plugins(
        ("my-lab", {"lab-1q": f"{PLUGINS}:LabOneQubit", "lab-2q": f"{PLUGINS}:lab_two_qubit"})
    )

    assert isinstance(get_scheduler_plugin("lab-1q"), LabOneQubit)
    assert get_scheduler_plugin("lab-2q") is sys.modules[PLUGINS].lab_two_qubit


def test_a_plugin_cannot_claim_a_built_in_name(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"resource-conflict-1q": f"{PLUGINS}:LabOneQubit"}))

    with pytest.raises(SchedulerRegistrationError, match="is built in") as excinfo:
        available_scheduler_plugins()
    assert "'my-lab'" in str(excinfo.value)


def test_two_plugins_cannot_claim_one_name(install_plugins: InstallPlugins) -> None:
    install_plugins(
        ("lab-a", {"lab-1q": f"{PLUGINS}:LabOneQubit"}),
        ("lab-b", {"lab-1q": f"{PLUGINS}:LabOneQubit"}),
    )

    with pytest.raises(SchedulerRegistrationError, match="is claimed by") as excinfo:
        available_scheduler_plugins()
    assert "'lab-a'" in str(excinfo.value)
    assert "'lab-b'" in str(excinfo.value)


def test_scheduler_spec_targets_are_validated_when_loaded(
    install_plugins: InstallPlugins,
) -> None:
    install_plugins(
        (
            "my-lab",
            {"needs-args": f"{PLUGINS}:NeedsArguments", "missing": f"{PLUGINS}:Missing"},
        )
    )

    with pytest.raises(SchedulerRegistrationError, match="cannot be built without arguments"):
        get_scheduler_plugin("needs-args")
    with pytest.raises(SchedulerRegistrationError, match="has no attribute 'Missing'"):
        get_scheduler_plugin("missing")


def test_registration_replaces_a_scheduler_spec(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"lab-1q": f"{PLUGINS}:LabOneQubit"}))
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


def test_a_wrong_kind_scheduler_spec_names_its_plugin(
    monkeypatch: pytest.MonkeyPatch, install_plugins: InstallPlugins
) -> None:
    _use_backend(monkeypatch, BaseBackend)
    install_plugins(("my-lab", {"lab-2q": f"{PLUGINS}:lab_two_qubit"}))

    with pytest.raises(SchedulerRegistrationError, match="plans TwoQubitScheduleInput") as excinfo:
        resolve_one_qubit_scheduler_plugin("any", "lab-2q")
    assert "plugin 'my-lab'" in str(excinfo.value)


def test_the_built_in_target_planner_is_identity() -> None:
    assert list_target_planners() == ["identity"]
    assert isinstance(get_target_planner("identity"), IdentityTargetPlanner)


def test_a_scheduler_spec_may_contribute_a_target_planner(install_plugins: InstallPlugins) -> None:
    install_plugins(
        ("my-lab", {"lab-planner": f"{PLUGINS}:LabPlanner", "lab-1q": f"{PLUGINS}:LabOneQubit"})
    )

    # The 1-qubit scheduler stays a scheduler plugin; only the planner is listed as one.
    assert list_target_planners() == ["identity", "lab-planner"]
    planner = get_target_planner("lab-planner")
    request = TargetPlanRequest("chip", "one_qubit", candidate_targets=("0", "1"))
    assert planner.plan(request).selected_targets == ("1", "0")
    with pytest.raises(SchedulerRegistrationError, match="is not a target planner"):
        get_target_planner("lab-1q")
    assert isinstance(get_scheduler_plugin("lab-1q"), LabOneQubit)


def test_target_planner_registration_rules(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"lab-planner": f"{PLUGINS}:LabPlanner"}))

    with pytest.raises(SchedulerRegistrationError, match="is built in"):
        register_target_planner("identity", IdentityTargetPlanner)
    with pytest.raises(SchedulerRegistrationError, match="is not a target planner"):
        # A scheduler plugin is refused at run time, whatever the caller's types say.
        register_target_planner("lab-1q", LabOneQubit())  # ty: ignore[invalid-argument-type]
    register_target_planner("lab-planner", IdentityTargetPlanner)
    # A registration replaces the plugin's planner of the same name.
    assert isinstance(get_target_planner("lab-planner"), IdentityTargetPlanner)
    with pytest.raises(SchedulerRegistrationError, match="already registered"):
        register_target_planner("lab-planner", LabPlanner)
    register_target_planner("lab-planner", LabPlanner, overwrite=True)
    assert isinstance(get_target_planner("lab-planner"), LabPlanner)
    with pytest.raises(ValueError, match="Unknown target planner 'missing'"):
        get_target_planner("missing")


def test_a_plugin_cannot_claim_the_built_in_planner_name(
    install_plugins: InstallPlugins,
) -> None:
    install_plugins(("my-lab", {"identity": f"{PLUGINS}:LabPlanner"}))

    with pytest.raises(SchedulerRegistrationError, match="'identity' is built in"):
        list_target_planners()


def test_a_planner_module_that_cannot_be_imported_is_not_hidden(
    install_plugins: InstallPlugins,
) -> None:
    install_plugins(("my-lab", {"lazy-planner": "qdash_missing_planner_module:Planner"}))

    with pytest.raises(ImportError, match="'lazy-planner' could not be imported"):
        list_target_planners()


def test_a_target_planner_is_never_a_scheduler_plugin(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"lab-planner": f"{PLUGINS}:LabPlanner"}))

    with pytest.raises(SchedulerRegistrationError, match="is not a scheduler plugin"):
        get_scheduler_plugin("lab-planner")
    with pytest.raises(SchedulerRegistrationError, match="is not a scheduler plugin"):
        # Refused at run time, whatever the caller's types say.
        register_scheduler_plugin("planner-as-1q", LabPlanner())  # ty: ignore[invalid-argument-type]


def test_a_malformed_target_planner_is_reported_not_left_out(
    install_plugins: InstallPlugins,
) -> None:
    install_plugins(("my-lab", {"mutable-planner": f"{PLUGINS}:MutableKindsPlanner"}))

    with pytest.raises(SchedulerRegistrationError, match="frozenset of str 'supported_kinds'"):
        list_target_planners()
    with pytest.raises(SchedulerRegistrationError, match="is not a scheduler plugin"):
        get_scheduler_plugin("mutable-planner")
