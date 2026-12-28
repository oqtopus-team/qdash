"""The task catalogs plugins ship, which the API serves instead of the task sources."""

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
from qdash.api.lib.backend_manifest import (
    BackendManifest,
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.lib.task_catalog import (
    TASK_CATALOG_FILENAME,
    TaskCatalog,
    TaskCatalogError,
    TaskCatalogFormatError,
    active_task_catalog,
    build_task_catalog,
    bundled_task_catalog_paths,
    bundled_task_directories,
    discover_tasks,
    load_bundled_task_catalog,
    parse_task_catalog,
    render_task_catalog,
)
from qdash.api.lib.task_catalog import catalog as catalog_module
from qdash.api.services.chip.service import _get_task_names_cached, get_task_names
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument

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
    clear_plugins_config_cache()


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


def test_shipped_catalogs_match_the_task_sources(live_catalog: TaskCatalog) -> None:
    """Fails when a bundled task source changes without regenerating the catalog."""
    paths = bundled_task_catalog_paths()

    assert set(paths) == set(live_catalog["backends"]) == {"qubex", "qubex_emulator"}
    for backend, tasks in live_catalog["backends"].items():
        expected = render_task_catalog({"version": 1, "backends": {backend: tasks}})
        assert paths[backend].read_text(encoding="utf-8") == expected, (
            f"The {backend} task catalog is stale; run: ./scripts/generate.sh generate-task-catalog"
        )


def test_the_catalogs_ship_inside_their_plugins() -> None:
    paths = bundled_task_catalog_paths()

    assert paths["qubex"] == ROOT / "plugins/qdash-qubex/src/qdash_qubex/task_catalog.json"
    assert paths["qubex_emulator"] == (
        ROOT / "plugins/qdash-qubex-emulator/src/qdash_qubex_emulator/task_catalog.json"
    )
    assert not list((ROOT / "src/qdash").rglob("*task_catalog*.json"))


def test_generator_check_fails_when_a_shipped_catalog_drifts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_script()
    copies = {}
    for backend, path in bundled_task_catalog_paths().items():
        copies[backend] = tmp_path / backend / path.name
        copies[backend].parent.mkdir()
        shutil.copyfile(path, copies[backend])
    monkeypatch.setattr(script, "bundled_task_catalog_paths", lambda: copies)
    check = ["generate_task_catalog.py", "--check"]

    monkeypatch.setattr(sys, "argv", check)
    script.main()

    copies["qubex"].write_text('{"version": 1, "backends": {"qubex": []}}\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="stale"):
        script.main()

    monkeypatch.setattr(sys, "argv", check[:-1])
    script.main()
    monkeypatch.setattr(sys, "argv", check)
    script.main()
    assert "CheckRabi" in {
        task["name"] for task in json.loads(copies["qubex"].read_text())["backends"]["qubex"]
    }


def test_generator_refuses_a_backend_no_plugin_ships_a_catalog_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "calibtasks"
    shutil.copytree(CALIBTASKS, source, ignore=shutil.ignore_patterns("__pycache__"))
    (source / "drift").mkdir()
    (source / "drift/drift_probe.py").write_text(
        'class DriftProbe:\n    name = "DriftProbeTask"\n    task_type = "qubit"\n',
        encoding="utf-8",
    )
    script = _load_script()
    monkeypatch.setattr(sys, "argv", ["generate_task_catalog.py", "--source", str(source)])

    with pytest.raises(
        SystemExit, match=r"No plugin ships a task catalog for the backends \['drift'\]"
    ):
        script.main()


@pytest.fixture
def lab_catalogs(tmp_path: Path) -> Iterator[Path]:
    """Register lab backends whose shipped catalogs are well formed, broken, or foreign."""
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"version": 1, "backends": {"lab_good": [{"name": "LabTask"}]}}))
    foreign = tmp_path / "foreign.json"
    foreign.write_text(json.dumps({"version": 1, "backends": {"qubex": []}}))
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    undecodable = tmp_path / "undecodable.json"
    undecodable.write_bytes(b"\xff")
    clear_backend_manifest_cache()
    for name, path in (
        ("lab_good", good),
        ("lab_foreign", foreign),
        ("lab_broken", broken),
        ("lab_missing", tmp_path / "missing.json"),
        ("lab_undecodable", undecodable),
    ):
        register_backend_manifest(
            BackendManifest(
                name=name,
                bundled_task_module=f"{name}.tasks",
                bundled_task_catalog_resolver=lambda path=path: path,
            )
        )

    def failing_resolver() -> Path:
        raise RuntimeError("plugin data directory is gone")

    register_backend_manifest(
        BackendManifest(
            name="lab_failing",
            bundled_task_module="lab_failing.tasks",
            bundled_task_catalog_resolver=failing_resolver,
        )
    )
    yield tmp_path
    clear_backend_manifest_cache()


def test_a_broken_or_foreign_plugin_catalog_is_skipped(
    lab_catalogs: Path, caplog: pytest.LogCaptureFixture
) -> None:
    catalog = load_bundled_task_catalog()

    assert catalog["backends"]["lab_good"] == [{"name": "LabTask"}]
    assert not {"lab_foreign", "lab_broken", "lab_missing"} & set(catalog["backends"])
    assert {"qubex", "qubex_emulator"} <= set(catalog["backends"])
    assert "lists other backends ['qubex']" in caplog.text
    assert "broken.json is not valid UTF-8 JSON" in caplog.text


def test_a_catalog_that_is_not_utf8_is_skipped_beside_a_healthy_one(
    lab_catalogs: Path, caplog: pytest.LogCaptureFixture
) -> None:
    catalog = load_bundled_task_catalog()

    assert catalog["backends"]["lab_good"] == [{"name": "LabTask"}]
    assert "lab_undecodable" not in catalog["backends"]
    assert "undecodable.json is not valid UTF-8 JSON" in caplog.text


def test_a_failing_catalog_resolver_skips_only_its_backend(
    lab_catalogs: Path, caplog: pytest.LogCaptureFixture
) -> None:
    paths = bundled_task_catalog_paths()

    assert "lab_failing" not in paths
    assert paths["lab_good"] == lab_catalogs / "good.json"
    assert load_bundled_task_catalog()["backends"]["lab_good"] == [{"name": "LabTask"}]
    assert "Skipping the 'lab_failing' backend's task catalog: its resolver failed" in caplog.text
    assert "plugin data directory is gone" in caplog.text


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

    manifest = load_bundled_task_catalog()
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
    clear_plugins_config_cache()

    names = get_task_names()

    assert "CheckRabi" in names
    assert len(names) == len(load_bundled_task_catalog()["backends"]["qubex"])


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


def test_lab_rebuilds_catalog_once_per_api_process(
    monkeypatch: pytest.MonkeyPatch, live_catalog: TaskCatalog
) -> None:
    monkeypatch.setenv("QDASH_LAB_MODE", "1")
    first = active_task_catalog()
    assert first == live_catalog
    assert active_task_catalog() is first
    monkeypatch.delenv("QDASH_LAB_MODE")
    assert active_task_catalog() is not first


def test_lab_catalog_accepts_an_allowlisted_custom_task(
    no_task_directory: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A lab lists a task only ``CALIB_TASKS_EXTRA_PATHS`` defines, as the shipped catalogs do."""
    config = tmp_path / "config"
    (config / "app").mkdir(parents=True)
    (config / "app/plugins.yaml").write_text(
        "backends:\n  qubex_emulator:\n    tasks:\n      lab: [CheckT1, LabOnly]\n"
    )
    source = tmp_path / "extra/qubex_emulator/lab_only.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "from qdash.workflow.calibtasks.base import BaseTask\n\n\n"
        "class LabOnly(BaseTask):\n"
        "    name = 'LabOnly'\n    backend = 'qubex_emulator'\n    task_type = 'qubit'\n"
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config)
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", str(tmp_path / "extra"))
    clear_plugins_config_cache()
    lab_catalog = catalog_module._lab_task_catalog
    lab_catalog.cache_clear()
    try:
        with pytest.raises(TaskCatalogError, match="'LabOnly' for the qubex_emulator backend"):
            build_task_catalog(CALIBTASKS, bundled_task_directories())
        shipped = TaskFileService().list_task_info("qubex_emulator", enabled_only=True).tasks
        monkeypatch.setenv("QDASH_LAB_MODE", "1")
        lab = TaskFileService().list_task_info("qubex_emulator", enabled_only=True).tasks
        assert {task.name for task in lab} == {"CheckT1", "LabOnly"}
        assert {task.name for task in shipped} == {task.name for task in lab}
    finally:
        lab_catalog.cache_clear()
        clear_plugins_config_cache()
