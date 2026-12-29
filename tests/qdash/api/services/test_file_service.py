import os
import shutil
import tempfile
import zipfile
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from git import Repo

from qdash.api.lib.backend_manifest import (
    BackendManifest,
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.lib.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.api.services.file_service import FileService
from qdash.common.config.loader import ConfigLoader
from qdash.plugin_sdk import ConfigTreeSpec
from qdash.repository.backend_apply_lease import (
    LeaseHolder,
    LeaseMode,
    MongoBackendApplyLeaseStore,
    ResourceClaim,
)
from tests.qdash._config_remote import (
    PARAMS,
    TOKEN,
    advance_remote,
    make_remote,
    remote_file,
    remote_head,
    use_remote,
)
from tests.qdash.api._fs_swaps import swap_after_listing, swap_dir_for_link


def test_get_file_content_includes_saved_git_diff_base(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    config_dir.mkdir()
    file_path = config_dir / "settings.yaml"
    file_path.write_text("name: before\n", encoding="utf-8")
    repo = Repo.init(config_dir)
    repo.index.add(["settings.yaml"])
    repo.index.commit("Initial config")
    file_path.write_text("name: after\n", encoding="utf-8")

    result = FileService(config_base_path=config_dir).get_file_content("settings.yaml")

    assert result.content == "name: after\n"
    assert result.base_content == "name: before\n"
    assert result.is_saved_change is True


def test_get_file_content_marks_untracked_file_as_saved_change(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    config_dir.mkdir()
    repo = Repo.init(config_dir)
    tracked_file = config_dir / "tracked.yaml"
    tracked_file.write_text("tracked: true\n", encoding="utf-8")
    repo.index.add(["tracked.yaml"])
    repo.index.commit("Initial config")
    (config_dir / "new.yaml").write_text("new: true\n", encoding="utf-8")

    result = FileService(config_base_path=config_dir).get_file_content("new.yaml")

    assert result.base_content == ""
    assert result.is_saved_change is True


def test_uses_config_path_from_environment(monkeypatch, tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    config_dir.mkdir()
    (config_dir / "settings.yaml").write_text("name: test\n", encoding="utf-8")
    monkeypatch.setenv("CONFIG_PATH", str(config_dir))

    service = FileService()

    assert service._base_path == config_dir.resolve()
    assert [node.name for node in service.get_file_tree()] == ["settings.yaml"]


def test_qubex_config_path_wins_over_the_legacy_config_path(monkeypatch, tmp_path: Path) -> None:
    canonical, legacy = tmp_path / "canonical", tmp_path / "legacy"
    canonical.mkdir()
    legacy.mkdir()
    monkeypatch.setenv("QUBEX_CONFIG_PATH", str(canonical))
    monkeypatch.setenv("CONFIG_PATH", str(legacy))

    assert FileService()._base_path == canonical.resolve()


def test_database_only_backend_prefers_qubex_config_path(monkeypatch, tmp_path: Path) -> None:
    canonical, legacy = tmp_path / "canonical", tmp_path / "legacy"
    canonical.mkdir()
    legacy.mkdir()
    monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")
    monkeypatch.setenv("QUBEX_CONFIG_PATH", str(canonical))
    monkeypatch.setenv("CONFIG_PATH", str(legacy))

    assert FileService()._base_path == canonical.resolve()


def test_database_only_backend_skips_a_missing_qubex_config_path(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")
    monkeypatch.setenv("QUBEX_CONFIG_PATH", str(tmp_path / "missing"))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))

    assert FileService()._base_path == tmp_path.resolve()


def test_falls_back_to_container_qubex_config_path(monkeypatch) -> None:
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    monkeypatch.setattr("qdash_qubex.config.paths.QUBEX_CONFIG_BASE", Path("/tmp"))

    service = FileService()

    assert service._base_path == Path("/tmp")


def test_falls_back_to_repo_local_config_path_when_container_path_is_missing(
    monkeypatch,
) -> None:
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    monkeypatch.chdir(Path(__file__).parents[4])
    monkeypatch.setattr("qdash_qubex.config.paths.QUBEX_CONFIG_BASE", Path("/missing/qubex-config"))

    service = FileService()

    assert service._base_path == (Path.cwd() / "config/qubex-config").resolve()


def test_database_only_backend_serves_the_config_path_mount(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))

    assert FileService()._base_path == tmp_path.resolve()


def test_database_only_backend_falls_back_to_an_installed_backend_tree(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    register_backend_manifest(
        BackendManifest(
            name="other_lab", capabilities=(ConfigTreeSpec(root_resolver=lambda: tmp_path),)
        )
    )
    try:
        assert FileService()._base_path == tmp_path
    finally:
        clear_backend_manifest_cache()


def test_database_only_backend_without_any_tree_serves_no_qdash_config(monkeypatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_backend")
    monkeypatch.delenv("CONFIG_PATH", raising=False)
    monkeypatch.setattr("qdash.api.services.file_service.list_registered_backend_manifests", dict)

    base = FileService()._base_path

    assert base.name == "backend-config"
    assert not base.exists()


def test_defaults_to_the_tree_a_custom_backend_manifest_resolves(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_lab")
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "ignored"))
    register_backend_manifest(
        BackendManifest(
            name="my_lab", capabilities=(ConfigTreeSpec(root_resolver=lambda: tmp_path),)
        )
    )
    try:
        assert FileService()._base_path == tmp_path
    finally:
        clear_backend_manifest_cache()


def test_explicit_config_base_path_takes_precedence(monkeypatch, tmp_path: Path) -> None:
    explicit_dir = tmp_path / "explicit"
    explicit_dir.mkdir()
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "from-env"))

    service = FileService(config_base_path=explicit_dir)

    assert service._base_path == explicit_dir


def test_an_explicit_backend_serves_that_backends_tree(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_lab")
    default_tree = tmp_path / "default"
    other_tree = tmp_path / "other"
    register_backend_manifest(
        BackendManifest(
            name="my_lab", capabilities=(ConfigTreeSpec(root_resolver=lambda: default_tree),)
        )
    )
    register_backend_manifest(
        BackendManifest(
            name="other_lab", capabilities=(ConfigTreeSpec(root_resolver=lambda: other_tree),)
        )
    )
    try:
        assert FileService(backend="other_lab")._base_path == other_tree
        assert FileService(backend="")._base_path == default_tree
        assert FileService(backend="   ")._base_path == default_tree
        assert FileService()._base_path == default_tree
    finally:
        clear_backend_manifest_cache()


def test_an_explicit_database_only_backend_gets_no_other_backends_tree(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "my_lab")
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))
    register_backend_manifest(
        BackendManifest(
            name="my_lab", capabilities=(ConfigTreeSpec(root_resolver=lambda: tmp_path),)
        )
    )
    try:
        base = FileService(backend="db_only")._base_path
    finally:
        clear_backend_manifest_cache()

    assert base.name == "backend-config"
    assert base != tmp_path


@pytest.mark.parametrize("backend", ["My_Lab", "lab-1", "../lab"])
def test_an_invalid_backend_name_is_rejected(backend: str) -> None:
    with pytest.raises(ValidationError, match="Invalid backend name"):
        FileService(backend=backend)


def test_download_file_takes_relative_and_absolute_calibration_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calib_data = tmp_path / "calib_data"
    raw = calib_data / "alice" / "raw_data" / "rabi.nc"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"nc")
    (tmp_path / "secret.nc").write_bytes(b"secret")
    monkeypatch.setenv("CALIB_DATA_PATH", str(calib_data))
    service = FileService(config_base_path=tmp_path)

    for path in ("alice/raw_data/rabi.nc", str(raw), "/app/calib_data/alice/raw_data/rabi.nc"):
        assert Path(service.download_file(path).path) == raw.resolve()
    for path in ("../secret.nc", str(tmp_path / "secret.nc")):
        with pytest.raises(NotFoundError):
            service.download_file(path)


def test_download_zip_file_maps_config_parent_to_qubex_config(tmp_path: Path) -> None:
    config_parent = tmp_path / "config"
    config_dir = config_parent / "qubex-config"
    sibling_dir = config_parent / "other-config"
    target_file = config_dir / "64Qv3" / "config" / "wiring.yaml"
    sibling_file = sibling_dir / "secret.yaml"
    target_file.parent.mkdir(parents=True)
    sibling_file.parent.mkdir(parents=True)
    target_file.write_text("wiring: test\n", encoding="utf-8")
    sibling_file.write_text("secret: true\n", encoding="utf-8")

    service = FileService(config_base_path=config_dir)

    response = service.download_zip_file(str(config_parent))

    try:
        assert response.filename is not None
        assert response.filename.startswith("qubex-config_")
        with zipfile.ZipFile(response.path) as archive:
            file_names = [name for name in archive.namelist() if not name.endswith("/")]
            assert file_names == ["64Qv3/config/wiring.yaml"]
            assert archive.read("64Qv3/config/wiring.yaml").decode() == "wiring: test\n"
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_preserves_tree_for_relative_root(tmp_path: Path) -> None:
    """Zipping the relative root (".") keeps each file's chip-relative directory tree."""
    config_dir = tmp_path / "qubex-config"
    first_file = config_dir / "64Q" / "config" / "wiring.yaml"
    second_file = config_dir / "16Qtest" / "config" / "chip.yaml"
    first_file.parent.mkdir(parents=True)
    second_file.parent.mkdir(parents=True)
    first_file.write_text("wiring: test\n", encoding="utf-8")
    second_file.write_text("chip: test\n", encoding="utf-8")

    response = FileService(config_base_path=config_dir).download_zip_file(".")

    try:
        with zipfile.ZipFile(response.path) as archive:
            file_names = sorted(name for name in archive.namelist() if not name.endswith("/"))
            assert file_names == ["16Qtest/config/chip.yaml", "64Q/config/wiring.yaml"]
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_rejects_paths_outside_qubex_config(tmp_path: Path) -> None:
    config_dir = tmp_path / "config" / "qubex-config"
    outside_dir = tmp_path / "outside"
    config_dir.mkdir(parents=True)
    outside_dir.mkdir()

    service = FileService(config_base_path=config_dir)

    with pytest.raises(AppError) as exc_info:
        service.download_zip_file(str(outside_dir))

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Path outside config directory"


def _archived_files(response) -> dict[str, bytes]:
    with zipfile.ZipFile(response.path) as archive:
        return {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}


def test_download_zip_file_skips_file_link_outside_config(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    (config_dir / "64Q").mkdir(parents=True)
    (config_dir / "64Q" / "chip.yaml").write_text("chip: test\n", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret\n", encoding="utf-8")
    (config_dir / "64Q" / "leak.yaml").symlink_to(secret)

    response = FileService(config_base_path=config_dir).download_zip_file(".")

    try:
        files = _archived_files(response)
        assert files == {"64Q/chip.yaml": b"chip: test\n"}
        assert all(b"top secret" not in content for content in files.values())
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_does_not_follow_directory_links(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    (config_dir / "64Q").mkdir(parents=True)
    (config_dir / "64Q" / "chip.yaml").write_text("chip: test\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("top secret\n", encoding="utf-8")
    (config_dir / "outside-link").symlink_to(outside, target_is_directory=True)
    # A link back to an ancestor would loop forever if directory links were followed.
    (config_dir / "64Q" / "loop").symlink_to(config_dir, target_is_directory=True)

    response = FileService(config_base_path=config_dir).download_zip_file(".")

    try:
        assert _archived_files(response) == {"64Q/chip.yaml": b"chip: test\n"}
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_keeps_file_link_inside_config(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    (config_dir / "shared").mkdir(parents=True)
    (config_dir / "64Q").mkdir()
    (config_dir / "shared" / "params.yaml").write_text("p: 1\n", encoding="utf-8")
    (config_dir / "64Q" / "params.yaml").symlink_to(config_dir / "shared" / "params.yaml")
    (config_dir / "empty").mkdir()

    response = FileService(config_base_path=config_dir).download_zip_file(".")

    try:
        assert _archived_files(response) == {
            "64Q/params.yaml": b"p: 1\n",
            "shared/params.yaml": b"p: 1\n",
        }
        with zipfile.ZipFile(response.path) as archive:
            assert "empty/" in archive.namelist()
            assert archive.testzip() is None
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_rejects_single_file_link_outside_config(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    config_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret\n", encoding="utf-8")
    (config_dir / "leak.yaml").symlink_to(secret)

    with pytest.raises(ValidationError) as exc_info:
        FileService(config_base_path=config_dir).download_zip_file("leak.yaml")

    assert exc_info.value.status_code == 400


def test_download_zip_file_single_file_keeps_name(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    (config_dir / "64Q").mkdir(parents=True)
    (config_dir / "64Q" / "chip.yaml").write_text("chip: test\n", encoding="utf-8")

    response = FileService(config_base_path=config_dir).download_zip_file("64Q/chip.yaml")

    try:
        assert response.filename is not None
        assert response.filename.startswith("chip.yaml_")
        assert _archived_files(response) == {"chip.yaml": b"chip: test\n"}
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_skips_link_cycles_and_keeps_valid_files(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    (config_dir / "64Q").mkdir(parents=True)
    (config_dir / "64Q" / "chip.yaml").write_text("chip: test\n", encoding="utf-8")
    (config_dir / "64Q" / "alias.yaml").symlink_to("chip.yaml")
    (config_dir / "64Q" / "self.yaml").symlink_to("self.yaml")
    (config_dir / "64Q" / "ping.yaml").symlink_to("pong.yaml")
    (config_dir / "64Q" / "pong.yaml").symlink_to("ping.yaml")

    response = FileService(config_base_path=config_dir).download_zip_file(".")

    try:
        assert _archived_files(response) == {
            "64Q/alias.yaml": b"chip: test\n",
            "64Q/chip.yaml": b"chip: test\n",
        }
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_reports_single_link_cycle_as_missing(tmp_path: Path) -> None:
    config_dir = tmp_path / "qubex-config"
    config_dir.mkdir()
    (config_dir / "self.yaml").symlink_to("self.yaml")

    with pytest.raises(AppError) as exc_info:
        FileService(config_base_path=config_dir).download_zip_file("self.yaml")

    assert exc_info.value.status_code == 404


@pytest.fixture
def swap_tree(tmp_path: Path) -> tuple[Path, Path]:
    """A config tree with sibling directories and an outside directory with the same layout."""
    config_dir = tmp_path / "qubex-config"
    for name in ("a", "b", "c"):
        (config_dir / name).mkdir(parents=True)
        (config_dir / name / "params.yaml").write_text(f"{name}: inside\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "params.yaml").write_text("top secret\n", encoding="utf-8")
    return config_dir, outside


def test_download_zip_file_refuses_directory_swapped_for_link_before_descent(
    swap_tree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir, outside = swap_tree
    # "b" is listed as a directory, then swapped for a link while a sibling is read.
    swapped = swap_after_listing(
        monkeypatch,
        [config_dir / "a", config_dir / "c"],
        swap_dir_for_link(config_dir / "b", outside),
    )

    response = FileService(config_base_path=config_dir).download_zip_file(".")

    try:
        assert swapped == [True]
        files = _archived_files(response)
        assert all(b"top secret" not in content for content in files.values())
        assert files["a/params.yaml"] == b"a: inside\n"
        assert files["c/params.yaml"] == b"c: inside\n"
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_reads_files_from_the_listed_directory(
    swap_tree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir, outside = swap_tree
    # "b" is swapped for a link after its own entries were listed, before they are read.
    swapped = swap_after_listing(
        monkeypatch, [config_dir / "b"], swap_dir_for_link(config_dir / "b", outside)
    )

    response = FileService(config_base_path=config_dir).download_zip_file(".")

    try:
        assert swapped == [True]
        assert _archived_files(response) == {
            "a/params.yaml": b"a: inside\n",
            "b/params.yaml": b"b: inside\n",
            "c/params.yaml": b"c: inside\n",
        }
    finally:
        shutil.rmtree(Path(response.path).parent, ignore_errors=True)


def test_download_zip_file_refuses_single_file_whose_ancestor_was_swapped(
    swap_tree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir, outside = swap_tree
    service = FileService(config_base_path=config_dir)
    resolve = service._resolve_download_path

    def resolve_then_swap(path: str) -> Path:
        resolved = resolve(path)
        swap_dir_for_link(config_dir / "b", outside)()
        return resolved

    monkeypatch.setattr(service, "_resolve_download_path", resolve_then_swap)

    with pytest.raises(AppError) as exc_info:
        service.download_zip_file("b/params.yaml")

    assert exc_info.value.status_code == 404


# --- Workspaces: the same service serves config and knowledge ---


def _workspace_repo(tmp_path: Path) -> Path:
    repo_dir = tmp_path / "knowledge"
    repo_dir.mkdir()
    (repo_dir / "a").mkdir()
    (repo_dir / "a" / "index.md").write_text("# A\n", encoding="utf-8")
    (repo_dir / "task-knowledge.json").write_text("{}", encoding="utf-8")
    repo = Repo.init(repo_dir)
    repo.index.add(["a/index.md", "task-knowledge.json"])
    repo.index.commit("Initial knowledge")
    return repo_dir


def test_push_leaves_out_excluded_generated_files(tmp_path: Path) -> None:
    service = FileService(
        _workspace_repo(tmp_path), label="knowledge", push_exclude=("task-knowledge.json",)
    )

    assert [p.as_posix() for p in service._workspace_files()] == ["a/index.md"]


def test_save_runs_the_after_save_hook(tmp_path: Path) -> None:
    calls: list[str] = []
    service = FileService(_workspace_repo(tmp_path), after_save=lambda: calls.append("ran"))

    service.save_file_content("a/index.md", "# A edited\n")

    assert calls == ["ran"]
    assert (tmp_path / "knowledge" / "a" / "index.md").read_text() == "# A edited\n"


def test_failing_after_save_hook_keeps_the_file_and_reports(tmp_path: Path) -> None:
    def boom() -> None:
        raise RuntimeError("generator exploded")

    service = FileService(_workspace_repo(tmp_path), label="knowledge", after_save=boom)

    with pytest.raises(AppError) as exc_info:
        service.save_file_content("a/index.md", "# A edited\n")

    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "workspace_hook_failed"
    assert exc_info.value.detail == "Knowledge save done, but applying it failed"
    assert "generator exploded" in str(exc_info.value.__cause__)
    assert (tmp_path / "knowledge" / "a" / "index.md").read_text() == "# A edited\n"


def test_workspace_messages_name_the_workspace_and_its_repo_variable(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("KNOWLEDGE_REPO_URL", raising=False)
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    service = FileService(plain_dir, label="knowledge", repo_url_env="KNOWLEDGE_REPO_URL")

    assert service.get_git_status().message == "Knowledge directory is not a Git repository"
    with pytest.raises(AppError) as exc_info:
        service.git_pull_config()
    assert exc_info.value.detail == "The knowledge Git repository is not configured"
    # The variable is named only in the logged cause, not in the public message.
    assert "KNOWLEDGE_REPO_URL" in str(exc_info.value.__cause__)


def test_git_env_marks_the_mount_safe_and_keeps_the_token_out_of_urls(
    tmp_path: Path, monkeypatch
) -> None:
    # The bind-mounted repo is owned by the host user; the service must not
    # need a global safe.directory entry to read it, and credentials go through
    # a helper rather than the remote URL that .git/config would keep.
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.setenv("GITHUB_TOKEN", "s3cret")
    service = FileService(_workspace_repo(tmp_path))

    env = service._git_env()
    repo = service._open_repo()

    assert env["GIT_CONFIG_KEY_0"] == "safe.directory"
    assert env["GIT_CONFIG_KEY_1"] == "credential.helper"
    assert "s3cret" not in env["GIT_CONFIG_VALUE_1"]
    assert env["QDASH_GIT_TOKEN"] == "s3cret"  # noqa: S105 -- test value
    assert repo.git.environment()["GIT_CONFIG_COUNT"] == "2"
    assert service.get_git_status().branch in {"main", "master"}
    assert [r.url for r in repo.remotes] == []


def test_git_env_without_credentials_only_marks_the_mount_safe(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_USER", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    env = FileService(_workspace_repo(tmp_path))._git_env()

    assert env["GIT_CONFIG_COUNT"] == "1"
    assert "QDASH_GIT_TOKEN" not in env


def test_download_zip_file_closes_descriptors_when_archiving_fails(
    swap_tree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir, _ = swap_tree
    # Track the resources this download acquires instead of counting every open
    # descriptor in the process, which other tests and garbage collection change.
    opened: list[int] = []
    closed: list[int] = []
    archives: list[zipfile.ZipFile] = []
    temp_dirs: list[str] = []
    real_open, real_close, real_mkdtemp = os.open, os.close, tempfile.mkdtemp

    def tracking_open(*args: Any, **kwargs: Any) -> int:
        fd = real_open(*args, **kwargs)
        opened.append(fd)
        return fd

    def tracking_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    def tracking_mkdtemp(*args: Any, **kwargs: Any) -> str:
        temp_dirs.append(real_mkdtemp(*args, **kwargs))
        return temp_dirs[-1]

    class TrackingZipFile(zipfile.ZipFile):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            archives.append(self)

    def fail(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "open", tracking_open)
    monkeypatch.setattr(os, "close", tracking_close)
    monkeypatch.setattr(tempfile, "mkdtemp", tracking_mkdtemp)
    monkeypatch.setattr(zipfile, "ZipFile", TrackingZipFile)
    monkeypatch.setattr(FileService, "_archive_file", staticmethod(fail))

    with pytest.raises(AppError) as exc_info:
        FileService(config_base_path=config_dir).download_zip_file(".")

    assert exc_info.value.status_code == 500
    # The tree anchor, the walked directory, and the file being archived.
    assert len(opened) >= 3
    assert sorted(closed) == sorted(opened)
    assert len(archives) == 1
    assert archives[0].fp is None
    assert len(temp_dirs) == 1
    assert not Path(temp_dirs[0]).exists()


def test_validate_rejects_unsupported_file_type_with_400(tmp_path: Path) -> None:
    with pytest.raises(AppError) as exc_info:
        FileService(config_base_path=tmp_path).validate_file_content("a = 1", "toml")

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Unsupported file type. Use 'yaml' or 'json'"


def test_git_status_reports_missing_directory_as_404(tmp_path: Path) -> None:
    with pytest.raises(AppError) as exc_info:
        FileService(config_base_path=tmp_path / "missing").get_git_status()

    assert exc_info.value.status_code == 404


def test_pull_reports_missing_credentials_without_rewrapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_USER", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    with pytest.raises(AppError) as exc_info:
        FileService(config_base_path=tmp_path).git_pull_config()

    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "git_config_invalid"
    assert str(exc_info.value.__cause__).startswith("Missing required environment variables")


# --- Git sync follows github.branch against a local bare remote ---

_CONFIG_URL = "https://github.com/example/config.git"


@pytest.fixture
def config_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A local remote reached through ``CONFIG_REPO_URL``; ``github.branch`` is ``calibration``."""
    remote = make_remote(tmp_path)
    use_remote(monkeypatch, remote, "calibration")
    monkeypatch.setenv("CONFIG_REPO_URL", _CONFIG_URL)
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(f'[url "{remote.as_uri()}"]\n\tinsteadOf = {_CONFIG_URL}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    return remote


def test_pull_resets_an_existing_checkout_to_the_configured_branch(
    tmp_path: Path, config_remote: Path
) -> None:
    workspace = tmp_path / "workspace"
    Repo.clone_from(config_remote.as_uri(), str(workspace), branch="calibration", depth=1).close()
    service = FileService(config_base_path=workspace)
    pushed = advance_remote(config_remote, "calibration", tmp_path / "other", "branch: pushed\n")
    (workspace / PARAMS).write_text("local edit\n", encoding="utf-8")
    (workspace / "untracked.yaml").write_text("x: 1\n", encoding="utf-8")

    assert service.get_git_status().has_remote_updates is True
    result = service.git_pull_config()

    assert result.commit == pushed[:8]
    assert result.commit_message == "Advance calibration"
    assert (workspace / PARAMS).read_text() == "branch: pushed\n"
    assert not (workspace / "untracked.yaml").exists()
    assert service.get_git_status().has_remote_updates is False


def _take_checkout(mode: LeaseMode, resource: str = "config-repository") -> object:
    return MongoBackendApplyLeaseStore().try_acquire(
        ResourceClaim(resource, mode),
        LeaseHolder("run", "a starting session"),
        timedelta(minutes=1),
    )


def test_a_pull_is_refused_while_the_checkout_is_in_use(
    init_db: Any, tmp_path: Path, config_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.api.lib.backend_leases.REQUEST_WAIT_SECONDS", 0.0)
    workspace = tmp_path / "workspace"
    Repo.clone_from(config_remote.as_uri(), str(workspace), branch="calibration", depth=1).close()
    (workspace / PARAMS).write_text("calibrated\n", encoding="utf-8")
    service = FileService(config_base_path=workspace, lease_checkout=True)
    assert _take_checkout("shared") is not None

    with pytest.raises(ConflictError, match="a starting session") as refused:
        service.git_pull_config()

    assert refused.value.status_code == 409
    assert (workspace / PARAMS).read_text() == "calibrated\n"

    MongoBackendApplyLeaseStore().release_holder("run")
    service.git_pull_config()
    assert (workspace / PARAMS).read_text() == "branch: calibration\n"
    assert _take_checkout("exclusive") is not None


@pytest.mark.parametrize(
    ("resource", "mode", "refused"),
    [
        ("config-repository", "exclusive", True),
        ("config-repository", "shared", False),
        ("chip:64Q", "exclusive", True),
        ("chip:16Q", "exclusive", False),
    ],
)
def test_a_save_is_refused_only_while_its_chip_or_the_whole_checkout_is_changed(
    init_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resource: str,
    mode: LeaseMode,
    refused: bool,
) -> None:
    monkeypatch.setattr("qdash.api.lib.backend_leases.REQUEST_WAIT_SECONDS", 0.0)
    path = tmp_path / "64Q" / "params" / "t1.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("before\n", encoding="utf-8")
    service = FileService(config_base_path=tmp_path, lease_checkout=True)
    assert _take_checkout(mode, resource) is not None

    with pytest.raises(ConflictError) if refused else nullcontext():
        service.save_file_content("64Q/params/t1.yaml", "after\n")

    assert path.read_text() == ("before\n" if refused else "after\n")


def test_the_config_page_services_lease_the_checkout() -> None:
    from qdash.api.dependencies.config import get_config_file_service, get_file_service

    default = get_file_service()
    assert default._lease_checkout is True
    assert get_config_file_service(default, "qubex")._lease_checkout is True


def test_pull_clones_the_configured_branch_without_storing_the_token(
    tmp_path: Path, config_remote: Path
) -> None:
    workspace = tmp_path / "workspace"

    result = FileService(config_base_path=workspace).git_pull_config()

    assert result.commit == remote_head(config_remote, "calibration")[:8]
    assert (workspace / PARAMS).read_text() == "branch: calibration\n"
    with Repo(workspace) as repo:
        assert repo.active_branch.name == "calibration"
        assert [remote.url for remote in repo.remotes] == [_CONFIG_URL]
    assert TOKEN not in (workspace / ".git" / "config").read_text()


def test_explicit_branch_overrides_the_configured_branch(
    tmp_path: Path, config_remote: Path
) -> None:
    workspace = tmp_path / "workspace"

    FileService(config_base_path=workspace, branch="main").git_pull_config()

    assert (workspace / PARAMS).read_text() == "branch: main\n"


def test_push_opens_a_pull_request_against_the_configured_branch(
    tmp_path: Path, config_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    workspace = tmp_path / "workspace"
    service = FileService(config_base_path=workspace)
    service.git_pull_config()
    (workspace / PARAMS).write_text("branch: edited\n", encoding="utf-8")
    requests: list[dict[str, Any]] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        requests.append({"url": url, **kwargs})
        body = {"html_url": "https://github.com/example/config/pull/7", "number": 7}
        return httpx.Response(201, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)

    result = service.git_push_config("Edit params")

    assert result.pr_number == 7
    assert result.branch is not None
    [request] = requests
    assert request["url"] == "https://api.github.com/repos/example/config/pulls"
    assert request["json"]["base"] == "calibration"
    assert request["json"]["head"] == result.branch
    assert remote_file(config_remote, result.branch) == "branch: edited\n"
    with Repo(config_remote) as repo:
        pushed = repo.commit(result.branch)
        assert pushed.parents[0].hexsha == repo.commit("calibration").hexsha
        assert pushed.author.name == "github-actions[bot]"
    assert remote_file(config_remote, "calibration") == "branch: calibration\n"


def test_push_without_changes_creates_no_branch(
    tmp_path: Path, config_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    workspace = tmp_path / "workspace"
    service = FileService(config_base_path=workspace)
    service.git_pull_config()
    monkeypatch.setattr(httpx, "post", lambda *_a, **_k: pytest.fail("no pull request expected"))

    result = service.git_push_config("Nothing")

    assert result.message == "No changes to commit"
    assert result.commit is None
    with Repo(config_remote) as repo:
        assert sorted(head.name for head in repo.heads) == ["calibration", "main"]


def test_invalid_configured_branch_is_a_configuration_error(
    tmp_path: Path, config_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ConfigLoader, "load_workflow", lambda: {"github": {"branch": ""}})

    with pytest.raises(AppError) as exc_info:
        FileService(config_base_path=tmp_path / "workspace").git_pull_config()

    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "git_config_invalid"


@pytest.mark.parametrize("operation", ["pull", "push"])
def test_plain_http_repository_url_is_rejected_before_git_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("CONFIG_REPO_URL", "http://github.com/example/config.git")
    monkeypatch.setattr(Repo, "clone_from", lambda *_a, **_k: pytest.fail("git must not run"))
    service = FileService(config_base_path=tmp_path / "workspace")

    run = service.git_pull_config if operation == "pull" else lambda: service.git_push_config("U")

    with pytest.raises(AppError) as exc_info:
        run()

    assert isinstance(exc_info.value, OperationFailedError)
    assert exc_info.value.code == "git_config_invalid"
    assert "HTTPS" in str(exc_info.value.__cause__)


def test_status_does_not_fetch_over_plain_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    workspace = _workspace_repo(tmp_path)
    with Repo(workspace) as repo:
        repo.create_remote("origin", "http://github.com/example/config.git")
    monkeypatch.setattr(
        "qdash.api.services.file_service.fetch_branch",
        lambda *_a: pytest.fail("no fetch over plain HTTP"),
    )

    assert FileService(config_base_path=workspace).get_git_status().has_remote_updates is False
