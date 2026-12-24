"""Check that QDash core runs with neither Qubex plugin installed.

CI syncs the workspace without the ``qubex`` extras, uninstalls ``qdash-qubex`` and
``qdash-qubex-emulator``, and runs this script, so a core module that starts depending on a
Qubex plugin or on the qubex library fails the build. The script imports only core modules and
checks, one by one, that neither the plugins nor the ``qubex`` and ``qxcore`` libraries are
importable, that the workflow layer imports, that the API starts and serves a request, that no
Qubex manifest, task package, or configuration preset is assumed, that the task and flow
template catalogs still list, and that the config workspace falls back to the ``CONFIG_PATH``
mount for a database-only backend.

The lifespan check swaps MongoDB for an in-memory mongomock database, as the test suite does;
everything else in the API's startup runs. The task listing checks deploy the in-repository
``qdash-qibocal-emulator`` and ``qdash-tergite-emulator`` plugins, one at a time, through a
temporary ``plugins.yaml`` and list their tasks statically, without importing them.

Run it with ``uv run --no-sync python scripts/verify_core_without_qubex.py`` after
``uv sync --all-packages --all-groups`` and ``uv pip uninstall qdash-qubex qdash-qubex-emulator``.
In a development environment synced with ``--all-extras``, the qubex library stays installed;
pass ``--allow-qubex-library`` there to check only that the plugins are absent.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import os
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

QUBEX_PLUGIN_MODULES = ("qdash_qubex", "qdash_qubex_emulator")
# The Qubex libraries the plugins' backend extra installs; core must import neither.
QUBEX_LIBRARY_MODULES = ("qubex", "qxcore")
QUBEX_MODULE_PREFIXES = (*QUBEX_PLUGIN_MODULES, *QUBEX_LIBRARY_MODULES)
# The workflow-layer modules a worker on another backend imports before it builds a backend.
WORKFLOW_MODULES = (
    "qdash.workflow.backends",
    "qdash.workflow.engine",
    "qdash.workflow.calibtasks.loader",
)
QUBEX_BACKENDS = ("qubex", "qubex_emulator")
# A backend that publishes no manifest, so core treats it as database-only.
DATABASE_ONLY_BACKEND = "qibocal_emulator"
REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class StaticPlugin:
    """An in-repository plugin outside the workspace whose tasks core lists without importing."""

    backend: str
    description: str
    source: Path
    package: str
    tasks: frozenset[str]

    @property
    def task_module(self) -> str:
        return f"{self.package}.tasks"

    def plugins_yaml(self) -> str:
        return f"""\
default_backend: {self.backend}
backends:
  {self.backend}:
    description: "{self.description}"
    task_modules:
      - {self.task_module}
    tasks:
      One Qubit: [{", ".join(sorted(self.tasks))}]
"""


QIBOCAL_PLUGIN = StaticPlugin(
    backend=DATABASE_ONLY_BACKEND,
    description="Qibocal emulator",
    source=REPO_ROOT / "plugins/qdash-qibocal-emulator/src",
    package="qdash_qibocal_emulator",
    tasks=frozenset(
        {"CheckResonatorSpectroscopy", "CheckQubitSpectroscopy", "CheckRabi", "CheckT1"}
    ),
)
TERGITE_PLUGIN = StaticPlugin(
    backend="tergite_emulator",
    description="Tergite Tuner emulator",
    source=REPO_ROOT / "plugins/qdash-tergite-emulator/src",
    package="qdash_tergite_emulator",
    tasks=frozenset(
        {
            "CheckResonatorSpectroscopy",
            "CheckQubitSpectroscopy",
            "CheckRabi",
            "CheckRamsey",
            "CheckT1",
        }
    ),
)


class CheckFailedError(RuntimeError):
    """A core-without-Qubex expectation does not hold."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailedError(message)


@contextmanager
def _environment(**values: str | None) -> Iterator[None]:
    """Set (or, for ``None``, unset) environment variables for the block, then restore them."""
    previous = {name: os.environ.get(name) for name in values}
    for name, value in values.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _require_unimportable(modules: tuple[str, ...], remedy: str) -> None:
    for module in modules:
        _require(importlib.util.find_spec(module) is None, f"{module} is installed; {remedy}")
        try:
            importlib.import_module(module)
        except ModuleNotFoundError:
            continue
        raise CheckFailedError(f"importing {module} did not raise ModuleNotFoundError")


def check_plugins_absent() -> str:
    _require_unimportable(
        QUBEX_PLUGIN_MODULES, "uninstall qdash-qubex and qdash-qubex-emulator first"
    )
    return f"{' and '.join(QUBEX_PLUGIN_MODULES)} are not importable"


def check_qubex_library_absent() -> str:
    _require_unimportable(
        QUBEX_LIBRARY_MODULES, "sync without the qubex extras (drop --all-extras)"
    )
    return f"{' and '.join(QUBEX_LIBRARY_MODULES)} are not importable"


def _loaded_qubex_modules() -> list[str]:
    return sorted(
        name
        for name in sys.modules
        if any(name == prefix or name.startswith(f"{prefix}.") for prefix in QUBEX_MODULE_PREFIXES)
    )


def check_workflow_imports() -> str:
    # Importing qdash.workflow connects to MongoDB unless ENV=test, as in the test suite.
    with _environment(ENV="test"):
        for module in WORKFLOW_MODULES:
            importlib.import_module(module)
    leaked = _loaded_qubex_modules()
    _require(not leaked, f"importing the workflow layer loaded Qubex modules: {leaked}")
    return f"{', '.join(WORKFLOW_MODULES)} import without loading a Qubex module"


def check_api_starts() -> str:
    from qdash.api.main import app

    schema = app.openapi()
    _require(isinstance(schema, dict), "app.openapi() did not return a dict")
    paths = schema.get("paths")
    _require(bool(paths), "the OpenAPI document has no paths")
    return f"qdash.api.main imports and serves an OpenAPI document with {len(paths)} paths"


@contextmanager
def _in_memory_database() -> Iterator[None]:
    """Point the API's session at an in-memory mongomock database for the block."""
    import mongomock

    from qdash.api.db import session

    client: mongomock.MongoClient[dict[str, Any]] = mongomock.MongoClient()
    session.set_test_client(client, db_name="qdash_core_without_qubex")
    try:
        yield
    finally:
        session.close_db()


def check_api_lifespan() -> str:
    from fastapi.testclient import TestClient

    from qdash.api.main import app

    with (
        _environment(
            DEFAULT_BACKEND=DATABASE_ONLY_BACKEND,
            QDASH_ADMIN_USERNAME=None,
            QDASH_ADMIN_PASSWORD=None,
        ),
        _in_memory_database(),
        TestClient(app) as client,
    ):
        response = client.get("/health")
        _require(
            response.status_code == 200,
            f"GET /health returned {response.status_code}: {response.text}",
        )
    return "the API lifespan starts and stops, and GET /health returns 200"


def check_no_qubex_manifests() -> str:
    from qdash.api.lib.backend_manifest import list_registered_backend_manifests

    manifests = list_registered_backend_manifests()
    leaked = sorted(set(QUBEX_BACKENDS) & manifests.keys())
    _require(not leaked, f"Qubex backend manifests are still registered: {leaked}")
    return f"registered backend manifests: {sorted(manifests) or 'none'}"


def check_no_bundled_tasks() -> str:
    from qdash.api.lib.task_catalog import bundled_task_directories, bundled_task_modules

    modules = bundled_task_modules()
    directories = bundled_task_directories()
    _require(modules == {}, f"bundled_task_modules() is {modules}, expected {{}}")
    _require(directories == {}, f"bundled_task_directories() is {directories}, expected {{}}")
    return "no bundled task module or directory is located"


@contextmanager
def _static_deployment(plugin: StaticPlugin) -> Iterator[None]:
    """Configure a deployment of an in-repository plugin, and only that one, for the block."""
    from qdash.common.config.loader import ConfigLoader
    from qdash.common.config.plugins import clear_cache

    added_path = importlib.util.find_spec(plugin.package) is None
    if added_path:
        sys.path.insert(0, str(plugin.source))
        importlib.invalidate_caches()
    previous_config_dir = ConfigLoader._CONFIG_DIR  # noqa: SLF001 - no public override exists
    with tempfile.TemporaryDirectory() as config:
        app_dir = Path(config) / "app"
        app_dir.mkdir()
        (app_dir / "plugins.yaml").write_text(plugin.plugins_yaml(), encoding="utf-8")
        ConfigLoader._CONFIG_DIR = Path(config)  # noqa: SLF001
        clear_cache()
        try:
            with _environment(
                DEFAULT_BACKEND=None,
                CALIB_TASKS_PATH=None,
                CALTASKS_PATH=None,
                CALIB_TASKS_EXTRA_PATHS=None,
            ):
                yield
        finally:
            ConfigLoader._CONFIG_DIR = previous_config_dir  # noqa: SLF001
            clear_cache()
            if added_path:
                sys.path.remove(str(plugin.source))


def _check_task_listing(plugin: StaticPlugin) -> str:
    from qdash.api.services.task_file_service import TaskFileService

    with _static_deployment(plugin):
        service = TaskFileService(extra_paths=[])
        listed = service.list_task_info(plugin.backend).tasks
        enabled = service.list_task_info(plugin.backend, enabled_only=True).tasks
    names = {task.name for task in listed}
    _require(
        plugin.tasks <= names,
        f"TaskFileService lists {sorted(names)}, missing {sorted(plugin.tasks - names)}",
    )
    _require(
        {task.name for task in enabled} == plugin.tasks,
        f"enabled tasks are {sorted(task.name for task in enabled)}",
    )
    imported = [name for name in sys.modules if name.startswith(plugin.package)]
    _require(not imported, f"listing tasks imported plugin code: {imported}")
    return (
        f"TaskFileService lists {len(listed)} {plugin.backend} tasks from "
        f"{plugin.task_module} without importing it"
    )


def check_qibocal_task_listing() -> str:
    return _check_task_listing(QIBOCAL_PLUGIN)


def check_tergite_task_listing() -> str:
    return _check_task_listing(TERGITE_PLUGIN)


def check_no_presets() -> str:
    from qdash.api.services.chip import ChipConfigSetup

    presets = ChipConfigSetup(deployment_backend=lambda: DATABASE_ONLY_BACKEND).list_presets()
    _require(presets == [], f"{DATABASE_ONLY_BACKEND} offers presets {presets}, expected none")
    return f"the {DATABASE_ONLY_BACKEND} deployment offers no configuration preset"


def check_flow_templates() -> str:
    from qdash.api.services.flow.templates import TemplateCatalog

    templates = TemplateCatalog().list_templates(backend=DATABASE_ONLY_BACKEND)
    _require(isinstance(templates, list), "list_templates() did not return a list")
    return f"the flow template catalog lists {len(templates)} {DATABASE_ONLY_BACKEND} templates"


def check_file_service_fallback() -> str:
    from qdash.api.services.file_service import FileService

    with tempfile.TemporaryDirectory() as mount:
        expected = Path(mount).resolve()
        with _environment(DEFAULT_BACKEND=DATABASE_ONLY_BACKEND, CONFIG_PATH=mount):
            served = FileService()._base_path  # noqa: SLF001 - the workspace root under test
        _require(
            Path(served).resolve() == expected,
            f"FileService serves {served}, expected the CONFIG_PATH mount {expected}",
        )
    return f"FileService serves the CONFIG_PATH mount for the {DATABASE_ONLY_BACKEND} backend"


# The checks that make every later one meaningless when they fail.
PRECONDITIONS: tuple[tuple[str, Callable[[], str]], ...] = (
    ("Qubex plugins are absent", check_plugins_absent),
)
QUBEX_LIBRARY_CHECK: tuple[str, Callable[[], str]] = (
    "qubex and qxcore are absent",
    check_qubex_library_absent,
)
CHECKS: tuple[tuple[str, Callable[[], str]], ...] = (
    ("workflow layer imports", check_workflow_imports),
    ("API starts", check_api_starts),
    ("API lifespan serves requests", check_api_lifespan),
    ("no Qubex backend manifest", check_no_qubex_manifests),
    ("no bundled task package", check_no_bundled_tasks),
    ("qibocal_emulator task listing", check_qibocal_task_listing),
    ("tergite_emulator task listing", check_tergite_task_listing),
    ("no configuration preset", check_no_presets),
    ("flow templates list", check_flow_templates),
    ("FileService database-only fallback", check_file_service_fallback),
)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--allow-qubex-library",
        action="store_true",
        help=(
            "skip the check that qubex and qxcore are not importable, for a development "
            "environment synced with --all-extras; CI never passes it"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    preconditions = PRECONDITIONS
    if not args.allow_qubex_library:
        preconditions = (*preconditions, QUBEX_LIBRARY_CHECK)
    checks = (*preconditions, *CHECKS)
    failures = 0
    for number, (title, check) in enumerate(checks, start=1):
        try:
            detail = check()
        except Exception as exc:  # noqa: BLE001 - report every failing check, then exit 1
            failures += 1
            print(f"[{number}/{len(checks)}] FAIL {title}: {exc!r}", file=sys.stderr)
            if number <= len(preconditions):
                # Every later check is meaningless while a Qubex plugin or library is installed.
                break
            continue
        print(f"[{number}/{len(checks)}] ok   {title}: {detail}")
    if failures:
        print(f"Core without Qubex: {failures} check(s) failed", file=sys.stderr)
        return 1
    print("Core without Qubex: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
