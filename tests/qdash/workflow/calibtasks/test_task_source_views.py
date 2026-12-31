"""The worker and the API task catalog resolve the same task winners from the same sources.

Each source defines its tasks in classes whose names tell the source, so comparing class names
by task name shows that the API lists the class the worker runs.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import textwrap
from importlib.metadata import EntryPoints
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from qdash.api.lib.backend_manifest import clear_backend_manifest_cache
from qdash.api.lib.task_catalog import clear_declared_catalog_cache
from qdash.api.services.task_file_service import TaskFileService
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
from qdash.workflow.calibtasks import backend_tasks, extensions, loader

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PACKAGE = "qdash_source_views_lab"
SHARED = "Shared"


def tasks_source(*definitions: tuple[str, str], backend: str = "lab", catalog: bool = False) -> str:
    """Return a module that defines ``(class name, task name)`` tasks of ``backend``."""
    source = "from qdash.plugin_sdk import BaseTask\n"
    for class_name, task_name in definitions:
        source += textwrap.dedent(
            f"""

            class {class_name}(BaseTask):
                name = "{task_name}"
                backend = "{backend}"
                task_type = "qubit"
            """
        )
    if catalog:
        source += f"\n\nCATALOG = ({', '.join(name for name, _ in definitions)},)\n"
    return source


class Deployment:
    """A ``plugins.yaml``, installed plugins, and local task directories for one test."""

    def __init__(self, root: Path) -> None:
        self.site = root / "site-packages"
        self.config = root / "config"
        self.local = root / "local"

    def module(self, name: str, source: str) -> str:
        """Write module ``name`` of the test package and return its dotted path."""
        path = self.site.joinpath(PACKAGE, *name.split(".")).with_suffix(".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        importlib.invalidate_caches()
        return f"{PACKAGE}.{name.removesuffix('.__init__')}"

    def local_module(self, relative: str, source: str) -> None:
        path = self.local / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def configure(self, **backends: dict[str, Any]) -> None:
        document = yaml.safe_dump({"backends": backends})
        (self.config / "app" / "plugins.yaml").write_text(document, encoding="utf-8")
        clear_cache()

    @staticmethod
    def provide(
        backend: str, *modules: str, catalog: str | None = None, lender: str | None = None
    ) -> None:
        manifest = None if lender is None else BackendManifest(backend, inherits_tasks_from=lender)
        spec = BackendSpec(
            backend,
            adapter=f"{PACKAGE}.backend:Backend",
            manifest=manifest,
            task_modules=modules,
            task_catalog=catalog,
        )
        Deployment._install(f"{backend.replace('_', '-')}-backend", backends=(spec,))

    @staticmethod
    def contribute(plugin_id: str, backend: str, *modules: str, catalog: str | None = None) -> None:
        Deployment._install(plugin_id, tasks=(TaskSpec(backend, modules, catalog),))

    @staticmethod
    def _install(plugin_id: str, **specs: Any) -> None:
        register_plugin(
            PluginSpec(plugin_id, plugin_id, "1", sdk_api_version=PLUGIN_SDK_API_VERSION, **specs)
        )
        clear_backend_manifest_cache()


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Deployment]:
    deployment = Deployment(tmp_path)
    for directory in (deployment.site / PACKAGE, deployment.config / "app", deployment.local):
        directory.mkdir(parents=True)
    (deployment.site / PACKAGE / "__init__.py").touch()
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH"):
        monkeypatch.delenv(name, raising=False)
    roots = os.pathsep.join(str(deployment.local / root) for root in ("site", "user"))
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", roots)
    monkeypatch.syspath_prepend(str(deployment.site))
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", deployment.config)
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    monkeypatch.setattr(loader, "_published", {})
    monkeypatch.setattr(loader, "_definitions", {})
    monkeypatch.setattr(extensions, "_failed_modules", set())
    caches = (
        clear_plugin_registry_cache,
        clear_backend_manifest_cache,
        clear_declared_catalog_cache,
    )
    for clear in caches:
        clear()
    deployment.configure()
    yield deployment
    for clear in (*caches, clear_cache):
        clear()
    prefixes = (PACKAGE, extensions.EXTENSION_PACKAGE_PREFIX)
    for name in [name for name in sys.modules if name.startswith(prefixes)]:
        del sys.modules[name]


def worker_view(backend: str = "lab") -> dict[str, str]:
    return {name: task.__name__ for name, task in backend_tasks(backend).items()}


def api_view(backend: str = "lab", *, enabled_only: bool = False) -> dict[str, str]:
    listed = TaskFileService().list_task_info(backend, enabled_only=enabled_only).tasks
    return {task.name: task.class_name for task in listed}


def assert_views(expected: dict[str, str], backend: str = "lab") -> None:
    # The API view comes first: listing tasks must not depend on the worker's imports.
    assert api_view(backend) == expected
    assert worker_view(backend) == expected


SOURCES = ("Own", "Configured", "ContributedA", "ContributedB", "Site", "User")
"""The sources of a backend, from the lowest to the highest precedence."""


@pytest.mark.parametrize("catalog", [False, True], ids=["parsed", "declared"])
@pytest.mark.parametrize("count", range(1, len(SOURCES) + 1))
def test_the_last_source_wins(lab: Deployment, count: int, *, catalog: bool) -> None:
    present = SOURCES[:count]
    plugin_sources = {
        source: lab.module(
            source.lower(), tasks_source((source, SHARED), (f"{source}Only", source), catalog=True)
        )
        for source in SOURCES[:4]
    }

    def catalog_of(source: str) -> str | None:
        return f"{plugin_sources[source]}:CATALOG" if catalog else None

    lab.provide("lab", plugin_sources["Own"], catalog=catalog_of("Own"))
    if "Configured" in present:
        lab.configure(lab={"task_modules": [plugin_sources["Configured"]]})
    # Registered in reverse, because plugins are ordered by id.
    for plugin_id, source in (("b-extra", "ContributedB"), ("a-extra", "ContributedA")):
        if source in present:
            lab.contribute(plugin_id, "lab", plugin_sources[source], catalog=catalog_of(source))
    for source in SOURCES[4:]:
        if source in present:
            lab.local_module(
                f"{source.lower()}/lab/tasks.py",
                tasks_source((source, SHARED), (f"{source}Only", source)),
            )

    assert_views({SHARED: present[-1], **{source: f"{source}Only" for source in present}})


def test_a_repeated_configured_module_wins_at_its_last_position(lab: Deployment) -> None:
    own = lab.module("own", tasks_source(("Own", SHARED)))
    other = lab.module("other", tasks_source(("Other", SHARED)))
    lab.provide("lab", own, other)

    lab.configure(lab={"task_modules": [own]})

    assert_views({SHARED: "Own"})


def test_a_contributed_module_does_not_undo_the_sources_after_its_first_position(
    lab: Deployment,
) -> None:
    own = lab.module("own", tasks_source(("Own", SHARED), ("OwnExtra", "Extra")))
    configured = lab.module("configured", tasks_source(("Configured", SHARED)))
    first = lab.module("first", tasks_source(("First", "Extra"), ("FirstLast", "Last")))
    second = lab.module("second", tasks_source(("Second", "Last")))
    lab.provide("lab", own)
    lab.configure(lab={"task_modules": [configured]})
    lab.contribute("a-extra", "lab", first)
    lab.contribute("b-extra", "lab", second, own)
    lab.contribute("c-extra", "lab", first)

    assert_views({SHARED: "Configured", "Extra": "First", "Last": "Second"})


@pytest.mark.parametrize("catalog", [False, True], ids=["parsed", "declared"])
def test_a_contributed_source_that_repeats_a_module_next_to_a_new_one(
    lab: Deployment, *, catalog: bool
) -> None:
    own = lab.module("own", tasks_source(("Own", "Own"), catalog=True))
    override = lab.module("override", tasks_source(("Override", "Own"), catalog=True))
    first = lab.module("first", tasks_source(("First", SHARED), catalog=True))
    replacement = lab.module("replacement", tasks_source(("Replacement", SHARED), catalog=True))
    lab.module("extra", tasks_source(("Extra", "Extra")))
    pack = lab.module(
        "pack",
        f"from {PACKAGE}.extra import Extra\nfrom {PACKAGE}.first import First\n"
        f"from {PACKAGE}.own import Own\n\nCATALOG = (First, Extra, Own)\n",
    )
    lab.provide("lab", own)
    lab.configure(lab={"task_modules": [override]})
    for plugin_id, module in (("a-extra", first), ("b-extra", replacement)):
        lab.contribute(plugin_id, "lab", module, catalog=f"{module}:CATALOG" if catalog else None)
    lab.contribute(
        "c-extra",
        "lab",
        first,
        f"{PACKAGE}.extra",
        own,
        catalog=f"{pack}:CATALOG" if catalog else None,
    )

    # A catalog describes its modules as a unit, so the whole source loads at its position.
    # Without one, a repeated module keeps its first position.
    if catalog:
        assert_views({SHARED: "First", "Own": "Own", "Extra": "Extra"})
    else:
        assert_views({SHARED: "Replacement", "Own": "Override", "Extra": "Extra"})


@pytest.mark.parametrize("imported_before", [False, True])
def test_a_package_without_an_enumeration_ignores_incidental_imports(
    lab: Deployment, *, imported_before: bool
) -> None:
    lab.module("tasks.a", tasks_source(("Selected", SHARED)))
    lab.module("tasks.z", tasks_source(("Last", SHARED)))
    lab.provide("lab", lab.module("tasks.__init__", "from .a import Selected  # noqa: F401\n"))
    if imported_before:
        importlib.import_module(f"{PACKAGE}.tasks.z")

    assert_views({SHARED: "Last"})


def test_modules_of_a_package_win_in_path_order_whatever_order_they_are_imported_in(
    lab: Deployment,
) -> None:
    lab.module("tasks.a_nested.probe", tasks_source(("Nested", SHARED), ("NestedOnly", "Nested")))
    lab.module("tasks.a_nested.__init__", "from .probe import Nested, NestedOnly  # noqa\n")
    lab.module("tasks.b_last", tasks_source(("Last", SHARED)))
    tasks = lab.module("tasks.__init__", "from .b_last import Last\nfrom . import a_nested\n")
    lab.provide("lab", tasks)

    assert_views({SHARED: "Last", "Nested": "NestedOnly"})


def test_files_of_a_package_that_are_no_submodules_define_no_task(lab: Deployment) -> None:
    lab.module("tasks.normal", tasks_source(("Normal", "Normal")))
    for name in ("__main__", "not-a-module", "__main__.nested", "not-a-package.nested"):
        lab.module(f"tasks.{name}", tasks_source(("Main", "Main")))
    lab.provide("lab", lab.module("tasks.__init__", ""))

    assert_views({"Normal": "Normal"})


def test_a_package_that_enumerates_its_tasks(lab: Deployment) -> None:
    lab.module("tasks.probe", tasks_source(("Probe", "Probe"), ("Sweep", "Sweep")))
    tasks = lab.module(
        "tasks.__init__", "from .probe import Probe, Sweep\n\nALL_TASKS = (Probe, Sweep)\n"
    )
    replaced = lab.module(
        "replacement",
        f"from {PACKAGE}.tasks import ALL_TASKS, Probe  # noqa: F401\n"
        + textwrap.dedent(
            """

            class LabProbe(Probe):
                name = "Probe"
                task_type = "qubit"
            """
        ),
    )
    lab.provide("lab", tasks)
    lab.contribute("extra", "lab", replaced)

    assert_views({"Probe": "LabProbe", "Sweep": "Sweep"})


def test_generated_tasks_with_a_declared_catalog(lab: Deployment) -> None:
    generated = lab.module(
        "generated",
        textwrap.dedent(
            """
            from qdash.plugin_sdk import BaseTask

            TASKS = [
                type(
                    f"Generated{name}",
                    (BaseTask,),
                    {
                        "__module__": __name__,
                        "name": name,
                        "backend": "lab",
                        "task_type": "qubit",
                    },
                )
                for name in ("Ramsey", "Echo")
            ]
            """
        ),
    )
    lab.provide("lab", generated, catalog=f"{generated}:TASKS")

    assert_views({"Ramsey": "GeneratedRamsey", "Echo": "GeneratedEcho"})


def _lend(lab: Deployment, **settings: Any) -> None:
    """Install ``lender`` and ``borrower``, whose sources replace tasks at every level."""
    lender = lab.module(
        "lender",
        tasks_source(
            *((f"Lender{name}", name) for name in ("Lent", "Replaced", "Local", "Hidden", SHARED)),
            backend="lender",
        ),
    )
    replacement = lab.module(
        "replacement", tasks_source(("ContributedReplaced", "Replaced"), backend="lender")
    )
    borrower = lab.module(
        "borrower",
        tasks_source(("BorrowerShared", SHARED), ("BorrowerOnly", "Only"), backend="borrower"),
    )
    lab.provide("lender", lender)
    lab.contribute("lender-extra", "lender", replacement)
    lab.local_module("site/lender/a.py", tasks_source(("SiteLocal", "Local"), backend="lender"))
    lab.provide("borrower", borrower, lender="lender")
    lab.configure(borrower=settings)


@pytest.mark.parametrize("first", ["lender", "borrower"])
def test_a_borrower_runs_the_resolved_tasks_of_its_lender(lab: Deployment, first: str) -> None:
    _lend(lab, disabled_tasks=["Hidden"])
    backend_tasks(first)

    assert_views(
        {
            SHARED: "BorrowerShared",
            "Only": "BorrowerOnly",
            "Lent": "LenderLent",
            "Replaced": "ContributedReplaced",
            "Local": "SiteLocal",
        },
        "borrower",
    )
    assert worker_view("lender")["Hidden"] == "LenderHidden"


def test_a_borrower_with_a_task_list_borrows_only_those(lab: Deployment) -> None:
    _lend(lab, tasks={"One Qubit": ["Replaced", "Hidden", SHARED]}, disabled_tasks=["Hidden"])

    exposed = {"Replaced": "ContributedReplaced", SHARED: "BorrowerShared"}
    # The borrower's own unlisted task stays known to both, and the API lists it as disabled.
    assert worker_view("borrower") == {**exposed, "Only": "BorrowerOnly"}
    assert api_view("borrower", enabled_only=True) == exposed


def test_a_disabled_own_task_is_hidden_but_known(lab: Deployment) -> None:
    lab.provide("lab", lab.module("own", tasks_source(("Own", "Own"), ("Off", "Off"))))
    lab.configure(lab={"disabled_tasks": ["Off"]})

    assert_views({"Own": "Own", "Off": "Off"})
    assert api_view(enabled_only=True) == {"Own": "Own"}


@pytest.mark.parametrize(
    ("module", "error", "message"),
    [
        ("not a module", ValueError, "is malformed"),
        (f"{PACKAGE}.absent", ImportError, "could not be imported"),
    ],
)
def test_the_api_lists_the_rest_where_the_worker_refuses_a_broken_plugin_source(
    lab: Deployment,
    caplog: pytest.LogCaptureFixture,
    module: str,
    error: type[Exception],
    message: str,
) -> None:
    lab.provide("lab", lab.module("own", tasks_source(("Own", "Own"))))
    lab.configure(lab={"task_modules": [module]})

    with caplog.at_level(logging.WARNING):
        assert api_view() == {"Own": "Own"}
    assert module in caplog.text
    with pytest.raises(error, match=message):
        worker_view()


def test_a_broken_local_module_is_left_out_by_the_worker_only_when_it_fails_to_import(
    lab: Deployment,
) -> None:
    lab.provide("lab", lab.module("own", tasks_source(("Own", SHARED))))
    lab.local_module("site/lab/a.py", tasks_source(("Broken", SHARED)) + "\nraise RuntimeError\n")
    lab.local_module("site/lab/b.py", tasks_source(("Healthy", "Healthy")))

    # The API never runs the module, so it cannot know that the import fails.
    assert api_view() == {SHARED: "Broken", "Healthy": "Healthy"}
    assert worker_view() == {SHARED: "Own", "Healthy": "Healthy"}
