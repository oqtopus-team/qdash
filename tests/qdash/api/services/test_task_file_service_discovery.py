"""TaskFileService task discovery: backend path safety, links, and plugin task lists."""

from pathlib import Path

import pytest
from fastapi import HTTPException

from qdash.api.lib.task_catalog import discover_tasks, iter_python_files
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config import plugins as plugins_config
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from tests.qdash.api._fs_swaps import swap_after_listing, swap_dir_for_link

_TASK_SOURCE = 'class {cls}:\n    name: str = "{name}"\n'


def _write_task(path: Path, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_TASK_SOURCE.format(cls=name, name=name), encoding="utf-8")


@pytest.fixture
def calibtasks(tmp_path: Path) -> Path:
    base = tmp_path / "calibtasks"
    _write_task(base / "qubex_emulator" / "one_qubit" / "rabi.py", "FakeRabi")
    _write_task(base / "fakeextra" / "secret.py", "SiblingTask")
    _write_task(tmp_path / "outside" / "outside.py", "OutsideTask")
    return base


@pytest.mark.parametrize(
    "backend",
    ["../outside", "..", ".", "", "fake/one_qubit", "fake/../fake", ".hidden", "__pycache__"],
)
def test_list_task_info_rejects_backend_that_is_not_a_single_name(
    calibtasks: Path, backend: str
) -> None:
    with pytest.raises(HTTPException) as exc_info:
        TaskFileService(calibtasks).list_task_info(backend)

    assert exc_info.value.status_code == 400


def test_list_task_info_rejects_absolute_backend(calibtasks: Path) -> None:
    with pytest.raises(HTTPException) as exc_info:
        TaskFileService(calibtasks).list_task_info(str(calibtasks.parent / "outside"))

    assert exc_info.value.status_code == 400


def test_list_task_info_rejects_backend_link_outside_base(calibtasks: Path) -> None:
    (calibtasks / "escape").symlink_to(calibtasks.parent / "outside", target_is_directory=True)

    with pytest.raises(HTTPException) as exc_info:
        TaskFileService(calibtasks).list_task_info("escape")

    assert exc_info.value.status_code == 400


def test_list_task_info_reports_missing_backend(calibtasks: Path) -> None:
    with pytest.raises(HTTPException) as exc_info:
        TaskFileService(calibtasks).list_task_info("missing")

    assert exc_info.value.status_code == 404


def test_list_task_info_reads_only_the_named_backend(calibtasks: Path) -> None:
    """A sibling sharing the name as a prefix ("fakeextra") is not part of "qubex_emulator"."""
    tasks = TaskFileService(calibtasks).list_task_info("qubex_emulator").tasks

    assert [(task.name, task.file_path) for task in tasks] == [("FakeRabi", "one_qubit/rabi.py")]


def test_list_task_info_accepts_discovered_backend_without_config(calibtasks: Path) -> None:
    clear_plugins_config_cache()
    service = TaskFileService(calibtasks)

    assert "fakeextra" in [backend.name for backend in service.list_backends().backends]
    tasks = service.list_task_info("fakeextra").tasks

    assert [task.name for task in tasks] == ["SiblingTask"]
    assert tasks[0].enabled is False


def test_list_task_info_does_not_follow_links_out_of_backend(calibtasks: Path) -> None:
    backend = calibtasks / "qubex_emulator"
    outside = calibtasks.parent / "outside"
    (backend / "linked_dir").symlink_to(outside, target_is_directory=True)
    (backend / "linked_file.py").symlink_to(outside / "outside.py")
    (backend / "one_qubit" / "loop").symlink_to(backend, target_is_directory=True)
    (backend / "sibling.py").symlink_to(calibtasks / "fakeextra" / "secret.py")

    tasks = TaskFileService(calibtasks).list_task_info("qubex_emulator").tasks

    assert [task.name for task in tasks] == ["FakeRabi"]


def test_list_task_info_keeps_file_links_inside_backend(calibtasks: Path) -> None:
    backend = calibtasks / "qubex_emulator"
    (backend / "alias.py").symlink_to(backend / "one_qubit" / "rabi.py")

    tasks = (
        TaskFileService(calibtasks).list_task_info("qubex_emulator", sort_order="file_path").tasks
    )

    assert [task.file_path for task in tasks] == ["alias.py", "one_qubit/rabi.py"]


def test_list_task_info_skips_link_cycles(calibtasks: Path) -> None:
    backend = calibtasks / "qubex_emulator"
    (backend / "alias.py").symlink_to(backend / "one_qubit" / "rabi.py")
    (backend / "self.py").symlink_to("self.py")
    (backend / "ping.py").symlink_to("pong.py")
    (backend / "pong.py").symlink_to("ping.py")
    (backend / "one_qubit" / "loop").symlink_to("loop")

    tasks = (
        TaskFileService(calibtasks).list_task_info("qubex_emulator", sort_order="file_path").tasks
    )

    assert [(task.name, task.file_path) for task in tasks] == [
        ("FakeRabi", "alias.py"),
        ("FakeRabi", "one_qubit/rabi.py"),
    ]


@pytest.fixture
def swap_backend(calibtasks: Path) -> tuple[Path, Path]:
    """A backend with sibling directories and an outside directory with the same layout."""
    backend = calibtasks / "qubex_emulator"
    for name in ("a", "b", "c"):
        _write_task(backend / name / "task.py", f"Inside{name.upper()}")
    outside = calibtasks.parent / "outside"
    _write_task(outside / "task.py", "OutsideTask")
    return backend, outside


def test_list_task_info_refuses_backend_replaced_after_validation(
    calibtasks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = TaskFileService(calibtasks)
    resolve = service._resolve_source_backend_path

    def resolve_then_swap(base_path: Path, backend: str) -> Path:
        checked = resolve(base_path, backend)
        checked.rename(calibtasks / "original")
        checked.symlink_to(calibtasks.parent / "outside", target_is_directory=True)
        return checked

    monkeypatch.setattr(service, "_resolve_source_backend_path", resolve_then_swap)

    assert service.list_task_info("qubex_emulator").tasks == []


def test_task_discovery_refuses_directory_swapped_for_link_before_descent(
    swap_backend: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, outside = swap_backend
    # "b" is listed as a directory, then swapped for a link while a sibling is read.
    swapped = swap_after_listing(
        monkeypatch, [backend / "a", backend / "c"], swap_dir_for_link(backend / "b", outside)
    )

    tasks = discover_tasks(backend.parent, backend).tasks

    assert swapped == [True]
    names = {task.name for task in tasks}
    assert "OutsideTask" not in names
    assert {"FakeRabi", "InsideA", "InsideC"} <= names


def test_task_discovery_parses_files_from_the_listed_directory(
    swap_backend: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, outside = swap_backend
    # "b" is swapped for a link after its own entries were listed, before they are parsed.
    swapped = swap_after_listing(
        monkeypatch, [backend / "b"], swap_dir_for_link(backend / "b", outside)
    )

    tasks = discover_tasks(backend.parent, backend).tasks

    assert swapped == [True]
    assert [(task.name, task.file_path) for task in tasks] == [
        ("InsideA", "a/task.py"),
        ("InsideB", "b/task.py"),
        ("InsideC", "c/task.py"),
        ("FakeRabi", "one_qubit/rabi.py"),
    ]


def test_task_discovery_closes_descriptors_when_stopped_early(
    swap_backend: tuple[Path, Path],
) -> None:
    backend, _ = swap_backend
    baseline = len(list(Path("/dev/fd").iterdir()))

    files = iter_python_files(backend.parent, backend)
    assert next(files).parts == ("a", "task.py")
    files.close()

    assert len(list(Path("/dev/fd").iterdir())) == baseline


def _install_plugin_backends(monkeypatch: pytest.MonkeyPatch, *backends: str) -> None:
    """The installed plugins provide exactly ``backends`` and all of them load."""
    monkeypatch.setattr(plugins_config, "_plugin_backend_names", lambda: list(backends))
    monkeypatch.setattr(
        plugins_config,
        "_installed_backends",
        lambda: plugins_config._InstalledBackends(provided=backends, complete=True),
    )


def test_get_backend_config_accepts_adapter_without_exposing_it(
    monkeypatch, tmp_path: Path
) -> None:
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    (config_dir / "app" / "plugins.yaml").write_text(
        "default_backend: qubex\n"
        "backends:\n"
        "  qubex:\n    description: hw\n    tasks:\n      One Qubit: [CheckRabi]\n"
        "  my_backend:\n    description: lab\n    adapter: my_lab.backend:MyBackend\n"
        "    tasks:\n      One Qubit: [CheckT1]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    _install_plugin_backends(monkeypatch)
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    try:
        response = TaskFileService(calibtasks_base_path=tmp_path).get_backend_config()
    finally:
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()

    assert response.model_dump()["backends"] == {
        "qubex": {"description": "hw", "tasks": ["CheckRabi"]},
        "my_backend": {"description": "lab", "tasks": ["CheckT1"]},
    }


# --- Opt-out task exposure ---

_TYPED_TASK_SOURCE = 'class {name}:\n    name: str = "{name}"\n    task_type: str = "{task_type}"\n'


@pytest.fixture
def lab_backend(monkeypatch, tmp_path: Path):
    """A ``my_lab`` backend with three tasks, provided by a plugin, and a qubex entry."""
    base = tmp_path / "calibtasks"
    for name, task_type in (("LabRabi", "qubit"), ("LabT1", "qubit"), ("LabZZ", "coupling")):
        path = base / "my_lab" / f"{name.lower()}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_TYPED_TASK_SOURCE.format(name=name, task_type=task_type), "utf-8")
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    _install_plugin_backends(monkeypatch, "my_lab")
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)

    def write(content: str) -> TaskFileService:
        (config_dir / "app" / "plugins.yaml").write_text(content, encoding="utf-8")
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()
        return TaskFileService(calibtasks_base_path=base, extra_paths=[])

    yield write
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()


def _enabled(service: TaskFileService, backend: str) -> dict[str, str | None]:
    tasks = service.list_task_info(backend, enabled_only=True).tasks
    return {task.name: task.category for task in tasks}


def test_plugin_backend_without_a_plugins_yaml_entry_exposes_every_task(lab_backend) -> None:
    service = lab_backend("default_backend: qubex\nbackends:\n  qubex:\n    tasks: {}\n")

    assert _enabled(service, "my_lab") == {
        "LabRabi": "qubit",
        "LabT1": "qubit",
        "LabZZ": "coupling",
    }
    assert sorted(service.enabled_task_names("my_lab")) == ["LabRabi", "LabT1", "LabZZ"]
    config = service.get_backend_config().model_dump()
    assert config["backends"]["my_lab"]["description"] == ""
    assert sorted(config["backends"]["my_lab"]["tasks"]) == ["LabRabi", "LabT1", "LabZZ"]


def test_disabled_tasks_hide_auto_exposed_tasks(lab_backend) -> None:
    service = lab_backend(
        "default_backend: my_lab\nbackends:\n  my_lab:\n    disabled_tasks: [LabT1]\n"
    )

    assert _enabled(service, "my_lab") == {"LabRabi": "qubit", "LabZZ": "coupling"}
    hidden = next(t for t in service.list_task_info("my_lab").tasks if t.name == "LabT1")
    assert not hidden.enabled
    assert hidden.category is None
    config = service.get_backend_config().model_dump()
    assert config["categories"] == {"coupling": ["LabZZ"], "qubit": ["LabRabi"]}
    ordered = service.list_task_info("my_lab", sort_order="category", enabled_only=True).tasks
    assert [task.name for task in ordered] == ["LabZZ", "LabRabi"]


def test_explicit_task_list_still_limits_the_backend(lab_backend) -> None:
    service = lab_backend(
        "backends:\n  my_lab:\n    tasks:\n      Lab: [LabT1, LabRabi]\n"
        "    disabled_tasks: [LabRabi]\n"
    )

    assert _enabled(service, "my_lab") == {"LabT1": "Lab"}
    assert service.enabled_task_names("my_lab") == ["LabT1"]


def test_catalog_run_resolves_an_auto_exposed_task(lab_backend) -> None:
    from qdash.api.services.catalog_task_run import resolve_catalog_task

    service = lab_backend("backends:\n  my_lab:\n    disabled_tasks: [LabT1]\n")

    task, backend = resolve_catalog_task(service, "LabRabi", "my_lab")
    assert (task.name, backend) == ("LabRabi", "my_lab")
    with pytest.raises(HTTPException, match="not enabled"):
        resolve_catalog_task(service, "LabT1", "my_lab")
    with pytest.raises(HTTPException, match="not available"):
        resolve_catalog_task(service, "Missing", "my_lab")


def test_cached_task_list_follows_plugins_yaml_changes(lab_backend) -> None:
    service = lab_backend("backends:\n  my_lab: {}\n")
    assert set(_enabled(service, "my_lab")) == {"LabRabi", "LabT1", "LabZZ"}

    # The task sources are unchanged, so only the exposure settings can invalidate the cache.
    lab_backend("backends:\n  my_lab:\n    disabled_tasks: [LabRabi]\n")
    assert set(_enabled(service, "my_lab")) == {"LabT1", "LabZZ"}
    assert sorted(service.enabled_task_names("my_lab")) == ["LabT1", "LabZZ"]

    lab_backend("backends:\n  my_lab:\n    tasks:\n      Lab: [LabZZ]\n")
    assert _enabled(service, "my_lab") == {"LabZZ": "Lab"}


def test_cached_task_order_follows_reordered_categories(lab_backend) -> None:
    service = lab_backend(
        "backends:\n  my_lab:\n    tasks:\n      cat_a: [LabRabi]\n      cat_b: [LabT1]\n"
    )

    def ordered() -> list[str]:
        tasks = service.list_task_info("my_lab", sort_order="category", enabled_only=True).tasks
        return [task.name for task in tasks]

    assert ordered() == ["LabRabi", "LabT1"]

    lab_backend("backends:\n  my_lab:\n    tasks:\n      cat_b: [LabT1]\n      cat_a: [LabRabi]\n")
    assert ordered() == ["LabT1", "LabRabi"]
