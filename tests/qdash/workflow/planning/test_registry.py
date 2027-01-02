"""The registry discovers, validates and resolves the target planners of Workflow Core V2."""

from __future__ import annotations

import sys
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
    BackendManifest,
    BackendSpec,
    BaseBackend,
    IdentityTargetPlanner,
    PluginSpec,
    TargetPlan,
    TargetPlannerSpec,
    TargetPlanRequest,
)
from qdash.workflow.planning import registry
from qdash.workflow.planning.graph import resolve_step_planner
from qdash.workflow.planning.registry import (
    TargetPlannerRegistrationError,
    get_target_planner,
    list_target_planners,
    register_target_planner,
    resolve_target_planner,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import TargetPlanKind

PLUGINS = "qdash_test_scheduler_plugins"


class LabPlanner:
    name = "lab-planner"
    supported_kinds = frozenset({"one_qubit"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        return TargetPlan(tuple(reversed(request.candidate_targets)))


class OtherPlanner(LabPlanner):
    name = "other"


class MutableKindsPlanner:
    """A malformed planner: its kinds are a mutable set, not a frozenset."""

    name = "mutable-planner"

    def __init__(self) -> None:
        self.supported_kinds = {"one_qubit"}

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        return TargetPlan(request.candidate_targets)


class OldOneQubitScheduler:
    """A retired 1-qubit scheduler plugin: a name and a plan, no kinds."""

    name = "old-1q"

    def plan(self, request: object) -> object:
        return request


class NeedsArguments:
    def __init__(self, strategy: str) -> None:
        self.strategy = strategy


InstallPlugins = Callable[..., None]


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start each test with no registrations, no plugins and a test planner module."""
    monkeypatch.setattr(registry, "_registered_planners", {})
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    module = ModuleType(PLUGINS)
    module.LabPlanner = LabPlanner  # ty: ignore[missing-attribute]
    module.other_planner = OtherPlanner()  # ty: ignore[missing-attribute]
    module.MutableKindsPlanner = MutableKindsPlanner  # ty: ignore[missing-attribute]
    module.OldOneQubitScheduler = OldOneQubitScheduler  # ty: ignore[missing-attribute]
    module.NeedsArguments = NeedsArguments  # ty: ignore[missing-attribute]
    monkeypatch.setitem(sys.modules, PLUGINS, module)
    yield
    clear_plugin_registry_cache()


@pytest.fixture
def install_plugins() -> InstallPlugins:
    """Register plugins, each given as ``(plugin_id, {planner: target})``."""

    def install(*plugins: tuple[str, Mapping[str, str]]) -> None:
        for plugin_id, planners in plugins:
            register_plugin(
                PluginSpec(
                    id=plugin_id,
                    name=plugin_id,
                    version="1",
                    sdk_api_version=PLUGIN_SDK_API_VERSION,
                    target_planners=tuple(
                        TargetPlannerSpec(name=name, target=target)
                        for name, target in planners.items()
                    ),
                )
            )

    return install


def test_the_built_in_target_planner_is_identity() -> None:
    assert list_target_planners() == ["identity"]
    assert isinstance(get_target_planner("identity"), IdentityTargetPlanner)


def test_planner_specs_are_listed_without_importing_them(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"lazy-planner": "qdash_missing_planner_module:Planner"}))

    assert list_target_planners() == ["identity", "lazy-planner"]
    assert "qdash_missing_planner_module" not in sys.modules
    with pytest.raises(ImportError, match="'lazy-planner' could not be imported"):
        get_target_planner("lazy-planner")


def test_planner_specs_load_classes_and_instances(install_plugins: InstallPlugins) -> None:
    install_plugins(
        ("my-lab", {"lab-planner": f"{PLUGINS}:LabPlanner", "other": f"{PLUGINS}:other_planner"})
    )

    planner = get_target_planner("lab-planner")
    request = TargetPlanRequest("chip", "one_qubit", candidate_targets=("0", "1"))
    assert planner.plan(request).selected_targets == ("1", "0")
    assert get_target_planner("other") is sys.modules[PLUGINS].other_planner


def test_a_plugin_cannot_claim_the_built_in_planner_name(
    install_plugins: InstallPlugins,
) -> None:
    install_plugins(("my-lab", {"identity": f"{PLUGINS}:LabPlanner"}))

    with pytest.raises(TargetPlannerRegistrationError, match="'identity' is built in") as excinfo:
        list_target_planners()
    assert "'my-lab'" in str(excinfo.value)


def test_two_plugins_cannot_claim_one_name(install_plugins: InstallPlugins) -> None:
    install_plugins(
        ("lab-a", {"lab-planner": f"{PLUGINS}:LabPlanner"}),
        ("lab-b", {"lab-planner": f"{PLUGINS}:LabPlanner"}),
    )

    with pytest.raises(TargetPlannerRegistrationError, match="is claimed by") as excinfo:
        list_target_planners()
    assert "'lab-a'" in str(excinfo.value)
    assert "'lab-b'" in str(excinfo.value)


def test_planner_spec_targets_are_validated_when_loaded(install_plugins: InstallPlugins) -> None:
    install_plugins(
        (
            "my-lab",
            {
                "needs-args": f"{PLUGINS}:NeedsArguments",
                "missing": f"{PLUGINS}:Missing",
                "old-1q": f"{PLUGINS}:OldOneQubitScheduler",
                "mutable-planner": f"{PLUGINS}:MutableKindsPlanner",
            },
        )
    )

    with pytest.raises(TargetPlannerRegistrationError, match="cannot be built without arguments"):
        get_target_planner("needs-args")
    with pytest.raises(TargetPlannerRegistrationError, match="has no attribute 'Missing'"):
        get_target_planner("missing")
    # A retired scheduler plugin is no target planner: it is refused, never left out.
    with pytest.raises(TargetPlannerRegistrationError, match="is not a target planner"):
        get_target_planner("old-1q")
    with pytest.raises(TargetPlannerRegistrationError, match="frozenset of str 'supported_kinds'"):
        get_target_planner("mutable-planner")


def test_target_planner_registration_rules(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"lab-planner": f"{PLUGINS}:LabPlanner"}))

    with pytest.raises(TargetPlannerRegistrationError, match="is built in"):
        register_target_planner("identity", IdentityTargetPlanner)
    with pytest.raises(TargetPlannerRegistrationError, match="is not a target planner"):
        # A retired scheduler plugin is refused at run time, whatever the caller's types say.
        register_target_planner("old-1q", OldOneQubitScheduler())  # ty: ignore[invalid-argument-type]
    with pytest.raises(TargetPlannerRegistrationError, match="Invalid target planner name"):
        register_target_planner("Bad Name", LabPlanner)
    replacement = LabPlanner()
    register_target_planner("lab-planner", replacement)
    # A registration replaces the plugin's planner of the same name.
    assert get_target_planner("lab-planner") is replacement
    with pytest.raises(TargetPlannerRegistrationError, match="already registered"):
        register_target_planner("lab-planner", LabPlanner)
    register_target_planner("lab-planner", LabPlanner, overwrite=True)
    assert get_target_planner("lab-planner") is not replacement


def test_a_planner_is_registered_under_its_own_name(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"lab-alias": f"{PLUGINS}:LabPlanner"}))
    misnamed = "builds a planner named 'lab-planner'; register a planner under its own name"

    with pytest.raises(TargetPlannerRegistrationError, match=misnamed):
        get_target_planner("lab-alias")
    with pytest.raises(TargetPlannerRegistrationError, match=misnamed):
        register_target_planner("lab-other", LabPlanner())
    with pytest.raises(TargetPlannerRegistrationError, match=misnamed):
        resolve_step_planner("one_qubit", "picked", planners={"picked": LabPlanner()})


def test_an_unknown_planner_lists_the_known_ones(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"lab-planner": f"{PLUGINS}:LabPlanner"}))

    with pytest.raises(
        ValueError, match=r"Unknown target planner 'missing'\. Known target planners: 'identity', "
    ):
        get_target_planner("missing")


class _Backend(BaseBackend):
    name = "lab"

    @override
    def connect(self) -> None:
        return None


def _install_backend(
    default_target_planners: Mapping[TargetPlanKind, str], *, manifest: bool = True
) -> None:
    """A plugin whose ``lab`` backend names its default planners. Its adapter cannot be imported."""
    register_plugin(
        PluginSpec(
            id="lab-backend",
            name="lab-backend",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name="lab",
                    adapter="qdash_missing_backend_module:Backend",
                    manifest=BackendManifest(
                        name="lab", default_target_planners=default_target_planners
                    )
                    if manifest
                    else None,
                ),
            ),
        )
    )


@pytest.mark.parametrize("backend", ["lab", _Backend, _Backend()], ids=["name", "class", "object"])
def test_a_step_gets_its_named_planner_then_the_manifest_s_then_identity(
    install_plugins: InstallPlugins, backend: str | type[BaseBackend] | BaseBackend
) -> None:
    install_plugins(("my-lab", {"lab-planner": f"{PLUGINS}:LabPlanner"}))
    _install_backend({"one_qubit": "lab-planner"})

    assert resolve_target_planner("one_qubit", backend=backend).name == "lab-planner"
    assert resolve_target_planner("one_qubit", "identity", backend=backend).name == "identity"
    # A kind the manifest leaves out.
    assert resolve_target_planner("two_qubit", backend=backend).name == "identity"
    assert resolve_target_planner("one_qubit").name == "identity"


def test_a_backend_without_a_manifest_runs_every_candidate() -> None:
    _install_backend({}, manifest=False)

    assert resolve_target_planner("two_qubit", backend="lab").name == "identity"
    assert resolve_target_planner("two_qubit", backend="unknown").name == "identity"


def test_a_manifest_default_has_to_exist_and_plan_the_kind(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"lab-planner": f"{PLUGINS}:LabPlanner"}))
    _install_backend({"two_qubit": "lab-planner", "bringup": "missing"})

    with pytest.raises(TargetPlannerRegistrationError, match="does not plan 'two_qubit'"):
        resolve_target_planner("two_qubit", backend="lab")
    with pytest.raises(ValueError, match="Unknown target planner 'missing'"):
        resolve_target_planner("bringup", backend="lab")
