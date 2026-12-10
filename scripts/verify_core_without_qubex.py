"""Check that QDash core runs with neither Qubex plugin installed.

CI uninstalls ``qdash-qubex`` and ``qdash-qubex-emulator`` and runs this script, so a core
module that starts depending on a Qubex plugin fails the build. The script imports only
core modules and checks, one by one, that the API starts and serves a request, that no Qubex
manifest, task package, or configuration preset is assumed, that the task and flow template
catalogs still list, and that the config workspace falls back to the ``CONFIG_PATH`` mount
for a database-only backend.

The lifespan check swaps MongoDB for an in-memory mongomock database, as the test suite does;
everything else in the API's startup runs. The task listing check deploys the in-repository
``qdash-qibocal-emulator`` plugin through a temporary ``plugins.yaml`` and lists its tasks
statically, without importing it.

Run it with ``uv run --no-sync python scripts/verify_core_without_qubex.py`` after
``uv pip uninstall qdash-qubex qdash-qubex-emulator``.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

QUBEX_PLUGIN_MODULES = ("qdash_qubex", "qdash_qubex_emulator")
QUBEX_BACKENDS = ("qubex", "qubex_emulator")
# A backend that publishes no manifest, so core treats it as database-only.
DATABASE_ONLY_BACKEND = "qibocal_emulator"
REPO_ROOT = Path(__file__).resolve().parents[1]
QIBOCAL_PLUGIN_SRC = REPO_ROOT / "plugins/qdash-qibocal-emulator/src"
QIBOCAL_TASK_MODULE = "qdash_qibocal_emulator.tasks"
QIBOCAL_TASKS = {"CheckResonatorSpectroscopy", "CheckQubitSpectroscopy", "CheckRabi", "CheckT1"}
QIBOCAL_PLUGINS_YAML = f"""\
default_backend: {DATABASE_ONLY_BACKEND}
backends:
  {DATABASE_ONLY_BACKEND}:
    description: "Qibocal emulator"
    task_modules:
      - {QIBOCAL_TASK_MODULE}
    tasks:
      One Qubit: [{", ".join(sorted(QIBOCAL_TASKS))}]
"""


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


def check_plugins_absent() -> str:
    for module in QUBEX_PLUGIN_MODULES:
        _require(
            importlib.util.find_spec(module) is None,
            f"{module} is installed; uninstall qdash-qubex and qdash-qubex-emulator first",
        )
        try:
            importlib.import_module(module)
        except ModuleNotFoundError:
            continue
        raise CheckFailedError(f"importing {module} did not raise ModuleNotFoundError")
    return "qdash_qubex and qdash_qubex_emulator are not importable"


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
def _qibocal_deployment() -> Iterator[None]:
    """Configure a deployment of the in-repository Qibocal emulator plugin for the block."""
    from qdash.common.config.loader import ConfigLoader
    from qdash.common.config.plugins import clear_cache

    added_path = importlib.util.find_spec("qdash_qibocal_emulator") is None
    if added_path:
        sys.path.insert(0, str(QIBOCAL_PLUGIN_SRC))
        importlib.invalidate_caches()
    previous_config_dir = ConfigLoader._CONFIG_DIR  # noqa: SLF001 - no public override exists
    with tempfile.TemporaryDirectory() as config:
        app_dir = Path(config) / "app"
        app_dir.mkdir()
        (app_dir / "plugins.yaml").write_text(QIBOCAL_PLUGINS_YAML, encoding="utf-8")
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
                sys.path.remove(str(QIBOCAL_PLUGIN_SRC))


def check_task_listing() -> str:
    from qdash.api.services.task_file_service import TaskFileService

    with _qibocal_deployment():
        service = TaskFileService(extra_paths=[])
        listed = service.list_task_info(DATABASE_ONLY_BACKEND).tasks
        enabled = service.list_task_info(DATABASE_ONLY_BACKEND, enabled_only=True).tasks
    names = {task.name for task in listed}
    _require(
        QIBOCAL_TASKS <= names,
        f"TaskFileService lists {sorted(names)}, missing {sorted(QIBOCAL_TASKS - names)}",
    )
    _require(
        {task.name for task in enabled} == QIBOCAL_TASKS,
        f"enabled tasks are {sorted(task.name for task in enabled)}",
    )
    imported = [name for name in sys.modules if name.startswith("qdash_qibocal_emulator")]
    _require(not imported, f"listing tasks imported plugin code: {imported}")
    return (
        f"TaskFileService lists {len(listed)} {DATABASE_ONLY_BACKEND} tasks from "
        f"{QIBOCAL_TASK_MODULE} without importing it"
    )


def check_no_presets() -> str:
    from qdash.api.services.chip.config_scaffold import ChipConfigScaffolder

    presets = ChipConfigScaffolder(deployment_backend=lambda: DATABASE_ONLY_BACKEND).list_presets()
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


CHECKS: tuple[tuple[str, Callable[[], str]], ...] = (
    ("Qubex plugins are absent", check_plugins_absent),
    ("API starts", check_api_starts),
    ("API lifespan serves requests", check_api_lifespan),
    ("no Qubex backend manifest", check_no_qubex_manifests),
    ("no bundled task package", check_no_bundled_tasks),
    ("task listing", check_task_listing),
    ("no configuration preset", check_no_presets),
    ("flow templates list", check_flow_templates),
    ("FileService database-only fallback", check_file_service_fallback),
)


def main() -> int:
    failures = 0
    for number, (title, check) in enumerate(CHECKS, start=1):
        try:
            detail = check()
        except Exception as exc:  # noqa: BLE001 - report every failing check, then exit 1
            failures += 1
            print(f"[{number}/{len(CHECKS)}] FAIL {title}: {exc!r}", file=sys.stderr)
            if number == 1:
                # Every later check is meaningless while a Qubex plugin is installed.
                break
            continue
        print(f"[{number}/{len(CHECKS)}] ok   {title}: {detail}")
    if failures:
        print(f"Core without Qubex: {failures} check(s) failed", file=sys.stderr)
        return 1
    print("Core without Qubex: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
