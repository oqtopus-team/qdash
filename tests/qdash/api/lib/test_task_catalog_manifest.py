"""The built-in task catalog manifest the API serves instead of the workflow task sources."""

import importlib.util
import json
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from qdash.api.dependencies import get_task_file_service
from qdash.api.lib.task_catalog import (
    BUILTIN_TASK_CATALOG_PATH,
    TASK_CATALOG_FILENAME,
    TaskCatalog,
    TaskCatalogFormatError,
    build_task_catalog,
    bundled_task_directories,
    discover_tasks,
    load_builtin_task_catalog,
    parse_task_catalog,
    render_task_catalog,
)
from qdash.api.services.chip.service import _get_task_names_cached, get_task_names
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.backend import clear_cache as clear_backend_config_cache
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.project import ProjectDocument
from qdash.dbmodel.project_membership import ProjectMembershipDocument
from qdash.dbmodel.user import UserDocument

pytestmark = pytest.mark.xdist_group("task_catalog_manifest")

ROOT = Path(__file__).resolve().parents[4]
CALIBTASKS = ROOT / "src/qdash/workflow/calibtasks"
QUBEX_TASKS = ROOT / "plugins/qdash-qubex/src/qdash_qubex/tasks"
SCRIPT = ROOT / "scripts/generate_task_catalog.py"
SORT_ORDERS = (None, "name_only", "file_path", "category")


@pytest.fixture(scope="module")
def live_catalog() -> TaskCatalog:
    """The catalog a fresh AST scan of the built-in task sources produces."""
    return build_task_catalog(CALIBTASKS, bundled_task_directories())


@pytest.fixture
def no_task_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure no task directory, so ``TaskFileService()`` serves the built-in manifest."""
    monkeypatch.delenv("CALIB_TASKS_PATH", raising=False)
    monkeypatch.delenv("CALTASKS_PATH", raising=False)
    clear_backend_config_cache()


@pytest.fixture
def builtin_only(
    no_task_directory: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[None]:
    """Serve the built-in tasks with no workflow task sources reachable on disk.

    ``CALIB_TASKS_PATH`` names a directory that does not exist, the repository task
    directory does not exist from the working directory, and any source scan fails.
    """
    monkeypatch.setenv("CALIB_TASKS_PATH", str(tmp_path / "missing-calibtasks"))
    monkeypatch.chdir(tmp_path)

    def no_source_access(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the built-in catalog must not read task sources")

    monkeypatch.setattr("qdash.api.services.task_file_service.discover_tasks", no_source_access)
    monkeypatch.setattr("qdash.api.services.task_file_service.iter_python_files", no_source_access)
    get_task_file_service.cache_clear()
    _get_task_names_cached.cache_clear()
    yield
    get_task_file_service.cache_clear()
    _get_task_names_cached.cache_clear()


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("generate_task_catalog", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dump(
    service: TaskFileService, backend: str, sort_order: str | None, enabled: bool
) -> list[dict[str, Any]]:
    tasks = service.list_task_info(backend, sort_order=sort_order, enabled_only=enabled).tasks
    return [task.model_dump(mode="json") for task in tasks]


def test_checked_in_manifest_matches_the_task_sources(live_catalog: TaskCatalog) -> None:
    """Fails when a built-in task source changes without `task generate-task-catalog`."""
    assert BUILTIN_TASK_CATALOG_PATH.read_text(encoding="utf-8") == render_task_catalog(
        live_catalog
    ), "Built-in task catalog is stale; run: task generate-task-catalog"


def test_generator_check_fails_when_a_task_source_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "calibtasks"
    shutil.copytree(CALIBTASKS, source, ignore=shutil.ignore_patterns("__pycache__"))
    script = _load_script()
    check = ["generate_task_catalog.py", "--source", str(source), "--check"]

    monkeypatch.setattr(sys, "argv", check)
    script.main()

    (source / "drift").mkdir()
    (source / "drift/drift_probe.py").write_text(
        'class DriftProbe:\n    name = "DriftProbeTask"\n    task_type = "qubit"\n',
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match="stale"):
        script.main()

    output = tmp_path / "manifest.json"
    monkeypatch.setattr(sys, "argv", [*check[:-1], "--output", str(output)])
    script.main()
    monkeypatch.setattr(sys, "argv", [*check[:-1], "--output", str(output), "--check"])
    script.main()
    names = {task["name"] for task in json.loads(output.read_text())["backends"]["drift"]}
    assert "DriftProbeTask" in names


def test_builtin_endpoints_serve_without_task_sources(builtin_only: None, test_client) -> None:
    user = UserDocument(
        username="catalog_user",
        hashed_password="hashed",
        access_token="catalog_token",
        default_project_id="catalog_project",
        system_info=SystemInfoModel(),
    )
    user.insert()
    ProjectDocument(
        project_id="catalog_project",
        name="Catalog",
        owner_user_id=user.user_id,
        owner_username=user.username,
    ).insert()
    ProjectMembershipDocument(
        project_id="catalog_project",
        user_id=user.user_id,
        username=user.username,
        role=ProjectRole.OWNER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by=user.username,
    ).insert()
    headers = {"Authorization": "Bearer catalog_token", "X-Project-Id": "catalog_project"}

    backends = test_client.get("/task-files/backends", headers=headers)
    assert backends.status_code == 200, backends.text
    assert [backend["name"] for backend in backends.json()["backends"]] == [
        "qubex",
        "qubex_emulator",
    ]

    manifest = load_builtin_task_catalog()
    for backend in ("qubex_emulator", "qubex"):
        response = test_client.get(
            "/task-files/tasks", params={"backend": backend}, headers=headers
        )
        assert response.status_code == 200, response.text
        served = {task["name"] for task in response.json()["tasks"]}
        assert served == {task["name"] for task in manifest["backends"][backend]}

    missing = test_client.get("/task-files/tasks", params={"backend": "nope"}, headers=headers)
    assert missing.status_code == 404
    invalid = test_client.get("/task-files/tasks", params={"backend": ".."}, headers=headers)
    assert invalid.status_code == 400


def test_builtin_task_names_need_no_task_sources(
    builtin_only: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    clear_backend_config_cache()

    names = get_task_names()

    assert "CheckRabi" in names
    assert len(names) == len(load_builtin_task_catalog()["backends"]["qubex"])


@pytest.mark.parametrize("backend", ["qubex_emulator", "qubex"])
def test_builtin_listing_matches_the_previous_generated_catalog_listing(
    no_task_directory: None, live_catalog: TaskCatalog, tmp_path: Path, backend: str
) -> None:
    """The manifest serves what the catalog generated inside calibtasks/ used to serve."""
    previous_layout = tmp_path / "calibtasks"
    for name in live_catalog["backends"]:
        (previous_layout / name).mkdir(parents=True)
    (previous_layout / TASK_CATALOG_FILENAME).write_text(
        render_task_catalog(live_catalog), encoding="utf-8"
    )
    builtin = TaskFileService()
    previous = TaskFileService(calibtasks_base_path=previous_layout)
    assert builtin._base_path is None

    for sort_order in SORT_ORDERS:
        for enabled in (False, True):
            assert _dump(builtin, backend, sort_order, enabled) == _dump(
                previous, backend, sort_order, enabled
            ), (sort_order, enabled)


def test_builtin_qubex_listing_matches_a_source_scan(
    no_task_directory: None, tmp_path: Path
) -> None:
    """For qubex, which inherits nothing, the manifest equals a direct AST scan."""
    assert bundled_task_directories()["qubex"] == QUBEX_TASKS
    layout = tmp_path / "calibtasks"
    shutil.copytree(QUBEX_TASKS, layout / "qubex", ignore=shutil.ignore_patterns("__pycache__"))
    builtin = TaskFileService()
    scanned = TaskFileService(calibtasks_base_path=layout)

    for sort_order in SORT_ORDERS:
        for enabled in (False, True):
            assert _dump(builtin, "qubex", sort_order, enabled) == _dump(
                scanned, "qubex", sort_order, enabled
            ), (sort_order, enabled)
    assert builtin._base_path is None
    assert scanned.documentation_errors == []
    assert builtin.task_names("qubex") == [
        task.name for task in discover_tasks(QUBEX_TASKS, QUBEX_TASKS).tasks
    ]


def test_builtin_emulator_backend_includes_the_inherited_qubex_tasks(
    no_task_directory: None,
) -> None:
    names = TaskFileService().task_names("qubex_emulator")

    assert "QubexEmulatorBringUp" in names
    assert {"CheckRabi", "CheckT1"} <= set(names)


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"version": 2, "backends": {}},
        {"version": 1},
        {"version": 1, "backends": {"qubex": {}}},
        {"version": 1, "backends": {"qubex": ["task"]}},
    ],
    ids=["not-object", "other-version", "no-backends", "tasks-not-list", "task-not-object"],
)
def test_parse_task_catalog_rejects_other_shapes(document: object) -> None:
    with pytest.raises(TaskCatalogFormatError):
        parse_task_catalog(document)
