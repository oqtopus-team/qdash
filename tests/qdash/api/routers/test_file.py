"""The file routes read server files, so they need a user and stay inside their trees."""

import logging
import traceback
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from qdash.api.services.task_result_service import TaskResultService
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.user import UserDocument
from tests.qdash.api._operation_errors import ERRORS_LOGGER, assert_operation_failure


@pytest.fixture
def headers(init_db: object) -> dict[str, str]:
    UserDocument(
        username="alice",
        hashed_password="hashed",
        access_token="alice-token",
        system_info=SystemInfoModel(),
    ).insert()
    return {"Authorization": "Bearer alice-token"}


@pytest.fixture
def calib_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize(
    "path",
    ["/files/raw-data?path=/etc/hostname", "/config/files/tree", "/config/files/git/status"],
)
def test_file_routes_require_a_signed_in_user(test_client: TestClient, path: str) -> None:
    assert test_client.get(path).status_code in {401, 403}


def test_raw_data_serves_calibration_data(
    test_client: TestClient, headers: dict[str, str], calib_data: Path
) -> None:
    data = calib_data / "exec-1" / "raw.nc"
    data.parent.mkdir()
    data.write_bytes(b"netcdf")

    response = test_client.get("/files/raw-data", params={"path": str(data)}, headers=headers)

    assert response.status_code == 200
    assert response.content == b"netcdf"


@pytest.mark.parametrize("escape", ["absolute", "traversal"])
def test_raw_data_serves_nothing_outside_calibration_data(
    test_client: TestClient,
    headers: dict[str, str],
    calib_data: Path,
    tmp_path_factory: pytest.TempPathFactory,
    escape: str,
) -> None:
    secret = tmp_path_factory.mktemp("outside") / "secret.txt"
    secret.write_bytes(b"TOP-SECRET-CONTENT")
    path = (
        str(secret) if escape == "absolute" else f"{calib_data}/../{secret.parent.name}/secret.txt"
    )
    if escape == "traversal":
        target = calib_data.parent / secret.parent.name / "secret.txt"
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"TOP-SECRET-CONTENT")

    response = test_client.get("/files/raw-data", params={"path": path}, headers=headers)

    assert response.status_code == 404
    assert b"TOP-SECRET-CONTENT" not in response.content


def test_figure_archive_refuses_files_outside_calibration_data(
    calib_data: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    inside = calib_data / "figure.png"
    inside.write_bytes(b"png")
    secret = tmp_path_factory.mktemp("outside") / "secret.png"
    secret.write_bytes(b"TOP-SECRET-CONTENT")

    with pytest.raises(HTTPException) as exc_info:
        TaskResultService.create_figures_zip([str(inside), str(secret)], "figures.zip")

    assert exc_info.value.status_code == 400
    assert str(secret) in str(exc_info.value.detail)


@pytest.fixture
def config_workspace(tmp_path: Path) -> Iterator[Path]:
    """Serve the config file routes from a temporary workspace."""
    from qdash.api.dependencies import get_file_service
    from qdash.api.main import app
    from qdash.api.services.file_service import FileService

    workspace = tmp_path / "config"
    workspace.mkdir()
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_file_service] = lambda: FileService(config_base_path=workspace)
    try:
        yield workspace
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_unreadable_config_file_returns_code_message_and_logged_error_id(
    test_client: TestClient,
    headers: dict[str, str],
    config_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = config_workspace / "settings.yaml"
    target.write_text("a: 1\n", encoding="utf-8")
    secret = f"Permission denied: '{target}' token=ghp_SECRET"
    original = Path.read_text

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == target:
            raise PermissionError(secret)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)

    with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
        response = test_client.get(
            "/config/files/content", params={"path": "settings.yaml"}, headers=headers
        )

    assert_operation_failure(
        response,
        caplog,
        code="file_read_failed",
        message="Failed to read the file",
        cause=PermissionError,
        hidden=(str(config_workspace), "ghp_SECRET", "Permission denied"),
    )


def test_unwritable_config_file_returns_code_message_and_logged_error_id(
    test_client: TestClient,
    headers: dict[str, str],
    config_workspace: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (config_workspace / "settings.yaml").mkdir()

    with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
        response = test_client.put(
            "/config/files/content",
            json={"path": "settings.yaml", "content": "a: 2\n"},
            headers=headers,
        )

    assert_operation_failure(
        response,
        caplog,
        code="file_save_failed",
        message="Failed to save the file",
        cause=IsADirectoryError,
        hidden=(str(config_workspace), "Errno"),
    )


def test_config_file_expected_errors_and_success_keep_their_payloads(
    test_client: TestClient, headers: dict[str, str], config_workspace: Path
) -> None:
    missing = test_client.get(
        "/config/files/content", params={"path": "missing.yaml"}, headers=headers
    )
    assert missing.status_code == 404
    assert missing.json() == {"detail": "File not found: missing.yaml"}

    traversal = test_client.put(
        "/config/files/content", json={"path": "../outside.yaml", "content": ""}, headers=headers
    )
    assert traversal.status_code == 400
    assert traversal.json() == {"detail": "Path traversal detected"}

    (config_workspace / "binary.yaml").write_bytes(b"\xff\xfe\x00")
    binary = test_client.get(
        "/config/files/content", params={"path": "binary.yaml"}, headers=headers
    )
    assert binary.status_code == 400
    assert binary.json() == {"detail": "File is not a text file"}

    saved = test_client.put(
        "/config/files/content",
        json={"path": "settings.yaml", "content": "a: 2\n"},
        headers=headers,
    )
    assert saved.status_code == 200
    assert saved.json() == {"message": "File saved successfully", "path": "settings.yaml"}

    read = test_client.get(
        "/config/files/content", params={"path": "settings.yaml"}, headers=headers
    )
    assert read.status_code == 200
    assert read.json()["content"] == "a: 2\n"


def test_git_pull_without_credentials_returns_code_and_logged_error_id(
    test_client: TestClient,
    headers: dict[str, str],
    config_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    for name in ("GITHUB_USER", "GITHUB_TOKEN", "CONFIG_REPO_URL"):
        monkeypatch.delenv(name, raising=False)

    with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
        response = test_client.post("/config/files/git/pull", headers=headers)

    assert_operation_failure(
        response,
        caplog,
        code="git_config_invalid",
        message="The config Git repository is not configured",
        cause=RuntimeError,
        hidden=("GITHUB_TOKEN", "CONFIG_REPO_URL", "environment variables"),
    )


def test_zip_failure_returns_code_and_logged_error_id(
    test_client: TestClient,
    headers: dict[str, str],
    config_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from qdash.api.services.file_service import FileService

    (config_workspace / "settings.yaml").write_text("a: 1\n", encoding="utf-8")
    secret = f"No space left on device: '{config_workspace}'"

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(secret)

    monkeypatch.setattr(FileService, "_write_zip", fail)

    with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
        response = test_client.get("/files/zip", params={"path": "settings.yaml"}, headers=headers)

    assert_operation_failure(
        response,
        caplog,
        code="file_zip_failed",
        message="Failed to create the ZIP archive",
        cause=OSError,
        hidden=(str(config_workspace), "No space left"),
    )


def test_workspace_expected_errors_keep_their_payloads(
    test_client: TestClient, headers: dict[str, str], config_workspace: Path
) -> None:
    unsupported = test_client.post(
        "/config/files/validate", json={"content": "a = 1", "file_type": "toml"}, headers=headers
    )
    assert unsupported.status_code == 400
    assert unsupported.json() == {"detail": "Unsupported file type. Use 'yaml' or 'json'"}

    outside = test_client.get("/files/zip", params={"path": "/etc"}, headers=headers)
    assert outside.status_code == 400
    assert outside.json() == {"detail": "Path outside config directory"}

    missing_image = test_client.get(
        "/config/files/image", params={"path": "missing.png"}, headers=headers
    )
    assert missing_image.status_code == 404
    assert missing_image.json() == {"detail": "File not found: missing.png"}


@pytest.mark.parametrize("operation", ["pull", "push"])
def test_git_failure_keeps_the_token_out_of_the_response_and_the_log(
    test_client: TestClient,
    headers: dict[str, str],
    config_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    operation: str,
) -> None:
    from git import Repo
    from git.exc import GitCommandError

    planted = "FAKE-CREDENTIAL-0123456789"
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.setenv("GITHUB_TOKEN", planted)
    monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/example/config.git")
    stderr = (
        f"fatal: unable to access 'https://bot:{planted}@github.com/example/config.git/': "
        f"denied for {planted}"
    )

    def clone_from(*_args: Any, **_kwargs: Any) -> Repo:
        raise GitCommandError(["git", "clone"], 128, stderr)

    monkeypatch.setattr(Repo, "clone_from", clone_from)
    with caplog.at_level(logging.DEBUG):
        response = test_client.post(
            f"/config/files/git/{operation}", json={"commit_message": "Update"}, headers=headers
        )

    assert response.status_code == 500
    body = response.json()
    assert body["code"] == f"git_{operation}_failed"
    assert planted not in response.text
    assert planted not in caplog.text
    for record in caplog.records:
        assert planted not in record.getMessage()
        if isinstance(record.exc_info, tuple) and record.exc_info[1] is not None:
            assert planted not in "".join(traceback.format_exception(record.exc_info[1]))
    [summary] = [
        record
        for record in caplog.records
        if record.name == "qdash.api.services.file_service"
        and getattr(record, "error_id", None) == body["error_id"]
    ]
    assert "https://***@github.com/example/config.git/" in summary.getMessage()
    assert "denied for ***" in summary.getMessage()


def test_workspace_responses_keep_their_variable_shapes(
    test_client: TestClient, headers: dict[str, str], config_workspace: Path
) -> None:
    """Typed responses send only the keys the service set, as the dict responses did."""
    status = test_client.get("/config/files/git/status", headers=headers)
    valid = test_client.post(
        "/config/files/validate", json={"content": "a: 1", "file_type": "yaml"}, headers=headers
    )
    invalid = test_client.post(
        "/config/files/validate", json={"content": "{", "file_type": "json"}, headers=headers
    )

    assert status.json() == {
        "is_git_repo": False,
        "message": "Config directory is not a Git repository",
    }
    assert valid.json() == {"valid": True, "message": "Valid YAML"}
    assert set(invalid.json()) == {"valid", "message", "error"}
    assert invalid.json()["valid"] is False


def test_config_files_serve_a_named_backends_tree(
    test_client: TestClient,
    headers: dict[str, str],
    config_workspace: Path,
    tmp_path: Path,
) -> None:
    """``?backend=`` serves that backend's tree; without it the default workspace is served."""
    from qdash.api.lib.backend_manifest import (
        BackendManifest,
        clear_backend_manifest_cache,
        register_backend_manifest,
    )
    from qdash.plugin_sdk import ConfigTreeSpec

    (config_workspace / "default.yaml").write_text("a: 1\n", encoding="utf-8")
    other_tree = tmp_path / "other-tree"
    other_tree.mkdir()
    (other_tree / "other.yaml").write_text("b: 2\n", encoding="utf-8")
    register_backend_manifest(
        BackendManifest(
            name="other_lab", capabilities=(ConfigTreeSpec(root_resolver=lambda: other_tree),)
        )
    )
    try:
        named = test_client.get(
            "/config/files/tree", headers=headers, params={"backend": "other_lab"}
        )
        default = test_client.get("/config/files/tree", headers=headers)
        empty = test_client.get("/config/files/tree", headers=headers, params={"backend": ""})
    finally:
        clear_backend_manifest_cache()

    assert named.status_code == 200
    assert [node["name"] for node in named.json()] == ["other.yaml"]
    assert [node["name"] for node in default.json()] == ["default.yaml"]
    assert [node["name"] for node in empty.json()] == ["default.yaml"]


def test_config_files_of_a_database_only_backend_use_no_other_tree(
    test_client: TestClient,
    headers: dict[str, str],
    config_workspace: Path,
) -> None:
    (config_workspace / "default.yaml").write_text("a: 1\n", encoding="utf-8")

    response = test_client.get(
        "/config/files/content",
        headers=headers,
        params={"backend": "db_only", "path": "default.yaml"},
    )

    assert response.status_code == 404


def test_config_files_reject_an_invalid_backend(
    test_client: TestClient,
    headers: dict[str, str],
    config_workspace: Path,
) -> None:
    response = test_client.get("/config/files/tree", headers=headers, params={"backend": "Bad-1"})

    assert response.status_code == 400
    assert "Invalid backend name" in response.json()["detail"]
