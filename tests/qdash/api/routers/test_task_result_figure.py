"""HTTP tests for the figures of a task result and the list's paging parameters."""

import io
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from qdash.api.services.task_result_figure_preview import preview_cache
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument

HEADERS = {"Authorization": "Bearer test_token", "X-Project-Id": "proj-1"}
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


@pytest.fixture(autouse=True)
def _projects(init_db: Any) -> Iterator[None]:
    """Two projects with one member, and an empty preview cache."""
    user = UserDocument(
        username="test_user",
        hashed_password="hashed",
        access_token="test_token",
        default_project_id="proj-1",
        system_info=SystemInfoModel(),
    )
    user.insert()
    for project_id in ("proj-1", "proj-2"):
        ProjectDocument(
            project_id=project_id,
            name=project_id,
            owner_user_id=user.user_id,
            owner_username="test_user",
        ).insert()
        ProjectMembershipDocument(
            project_id=project_id,
            user_id=user.user_id,
            username="test_user",
            role=ProjectRole.VIEWER,
            status="active",
            invited_by="test_user",
        ).insert()
    preview_cache.clear()
    yield
    preview_cache.clear()


@pytest.fixture
def calib_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty calibration data tree next to a file outside it."""
    root = tmp_path / "calib_data"
    root.mkdir()
    Image.new("RGB", (400, 300)).save(tmp_path / "secret.png")
    monkeypatch.setenv("CALIB_DATA_PATH", str(root))
    return root


def _insert(figure_path: list[str] | None, *, task_id: str = "task-1") -> None:
    TaskResultHistoryDocument.get_collection().insert_one(
        {
            "project_id": "proj-1",
            "username": "test_user",
            "task_id": task_id,
            "name": "CheckRabi",
            "status": "completed",
            "figure_path": figure_path,
            "start_at": datetime(2026, 5, 5, tzinfo=UTC),
            "qid": "0",
            "execution_id": "exec-1",
            "chip_id": "chip-1",
        }
    )


def _get(
    client: TestClient,
    index: int = 0,
    *,
    headers: dict[str, str] = HEADERS,
    params: dict[str, str] | None = None,
) -> Any:
    return client.get(f"/task-results/task-1/figures/{index}", headers=headers, params=params)


@pytest.mark.parametrize(
    ("params", "size"),
    [
        ({}, (192, 144)),
        ({"variant": "thumbnail"}, (192, 144)),
        ({"variant": "preview"}, (840, 630)),
    ],
)
def test_figure_is_resized_to_the_variant(
    test_client: TestClient, calib_data: Path, params: dict[str, str], size: tuple[int, int]
) -> None:
    Image.new("RGB", (1600, 1200), "red").save(calib_data / "f.png")
    _insert(["f.png"])

    response = _get(test_client, params=params)

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.size == size
    assert response.headers["cache-control"] == "private, no-cache"
    assert response.headers["x-content-type-options"] == "nosniff"
    vary = {name.strip() for name in response.headers["vary"].split(",")}
    assert {"Authorization", "X-Project-Id"} <= vary


def test_the_disk_cache_changes_neither_the_response_nor_what_is_served(
    test_client: TestClient, calib_data: Path
) -> None:
    Image.new("RGB", (1600, 1200), "red").save(calib_data / "f.png")
    _insert(["f.png"])
    resized = _get(test_client)
    preview_cache.clear()

    from_disk = _get(test_client)

    [stored] = (calib_data / ".figure-preview-cache").rglob("*.webp")
    assert from_disk.status_code == 200
    assert from_disk.content == resized.content
    assert stored.read_bytes().endswith(resized.content)
    for header in ("content-type", "content-length", "etag", "cache-control", "vary"):
        assert from_disk.headers[header] == resized.headers[header]
    by_path = {"path": str(stored.relative_to(calib_data))}
    assert test_client.get("/executions/figure", params=by_path).status_code == 404


def test_a_configured_cache_is_not_served_under_another_spelling(
    test_client: TestClient, calib_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", str(calib_data / "previews"))
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    _insert(["f.png"])
    assert _get(test_client).status_code == 200
    [stored] = (calib_data / "previews").rglob("*.webp")
    shard, name = stored.parent.name, stored.name
    (calib_data / "alias").symlink_to(calib_data / "previews", target_is_directory=True)
    linked = next(item for item in ("0a", "0b") if item != shard)
    (calib_data / "linked").mkdir()
    (calib_data / "linked" / name).write_bytes(stored.read_bytes())
    (calib_data / "previews" / linked).symlink_to(calib_data / "linked", target_is_directory=True)

    for path in (
        f"previews/{shard}/{name}",
        f"PREVIEWS/{shard}/{name}",
        f"Previews/{shard.upper()}/{name.upper()}",
        f"alias/{shard}/{name}",
        f"previews/{linked}/{name}",
    ):
        for form in (path, str(calib_data / path)):
            response = test_client.get("/executions/figure", params={"path": form})
            assert response.status_code == 404, form
    by_path = {"path": "f.png"}
    assert test_client.get("/executions/figure", params=by_path).status_code == 200


@pytest.mark.parametrize("configured", ["off", "new-cache"])
def test_a_cache_configured_earlier_is_not_served(
    test_client: TestClient, calib_data: Path, monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", "previews")
    Image.new("RGB", (400, 300), "red").save(calib_data / "f.png")
    _insert(["f.png"])
    assert _get(test_client).status_code == 200
    [stored] = (calib_data / "previews").rglob("*.webp")
    shard, name = stored.parent.name, stored.name
    (calib_data / "alias").symlink_to(calib_data / "previews", target_is_directory=True)
    (calib_data / "alias.webp").symlink_to(stored)

    monkeypatch.setenv("QDASH_FIGURE_PREVIEW_CACHE_DIR", configured)

    for path in (
        f"previews/{shard}/{name}",
        f"PREVIEWS/{shard.upper()}/{name.upper()}",
        f"alias/{shard}/{name}",
        "alias.webp",
    ):
        for form in (path, str(calib_data / path)):
            response = test_client.get("/executions/figure", params={"path": form})
            assert response.status_code == 404, form
    by_path = {"path": "f.png"}
    assert test_client.get("/executions/figure", params=by_path).status_code == 200


def test_full_variant_returns_the_stored_file(test_client: TestClient, calib_data: Path) -> None:
    Image.new("RGB", (1600, 1200), "red").save(calib_data / "f.jpg")
    _insert(["f.jpg"])

    response = _get(test_client, params={"variant": "full"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content == (calib_data / "f.jpg").read_bytes()


@pytest.mark.parametrize("variant", ["thumbnail", "preview", "full"])
def test_svg_is_served_as_stored_and_sandboxed(
    test_client: TestClient, calib_data: Path, variant: str
) -> None:
    (calib_data / "f.svg").write_bytes(SVG)
    _insert(["f.svg"])

    response = _get(test_client, params={"variant": variant})

    assert response.status_code == 200
    assert response.content == SVG
    assert response.headers["content-type"] == "image/svg+xml"
    assert "sandbox" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_index_skips_empty_paths_like_the_count(test_client: TestClient, calib_data: Path) -> None:
    (calib_data / "f.svg").write_bytes(SVG)
    _insert(["", "f.svg"])

    [item] = test_client.get("/task-results", headers=HEADERS).json()["items"]

    assert item["figure_count"] == 1
    assert _get(test_client, 0).status_code == 200
    assert _get(test_client, 1).status_code == 404


def test_matching_etag_returns_not_modified(test_client: TestClient, calib_data: Path) -> None:
    Image.new("RGB", (400, 300)).save(calib_data / "f.png")
    _insert(["f.png"])
    etag = _get(test_client).headers["etag"]
    conditional = {**HEADERS, "If-None-Match": etag}

    unchanged = _get(test_client, headers=conditional)
    other_variant = _get(test_client, params={"variant": "preview"}, headers=conditional)
    Image.new("RGB", (800, 600), "blue").save(calib_data / "f.png")
    changed = _get(test_client, headers=conditional)

    assert unchanged.status_code == 304
    assert unchanged.content == b""
    assert unchanged.headers["etag"] == etag
    assert unchanged.headers["cache-control"] == "private, no-cache"
    assert "X-Project-Id" in unchanged.headers["vary"]
    assert other_variant.status_code == 200
    assert changed.status_code == 200
    assert changed.headers["etag"] != etag


def test_another_project_cannot_read_the_figure(test_client: TestClient, calib_data: Path) -> None:
    Image.new("RGB", (400, 300)).save(calib_data / "f.png")
    _insert(["f.png"])
    etag = _get(test_client).headers["etag"]

    response = _get(
        test_client, headers={**HEADERS, "X-Project-Id": "proj-2", "If-None-Match": etag}
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Task result 'task-1' not found"}


def test_figure_requires_authentication(test_client: TestClient, calib_data: Path) -> None:
    Image.new("RGB", (400, 300)).save(calib_data / "f.png")
    _insert(["f.png"])

    assert _get(test_client, headers={}).status_code == 401


@pytest.mark.parametrize("index", [-1, 1])
def test_index_out_of_range_is_not_found(
    test_client: TestClient, calib_data: Path, index: int
) -> None:
    Image.new("RGB", (400, 300)).save(calib_data / "f.png")
    _insert(["f.png"])

    assert _get(test_client, index).status_code == 404


def test_result_without_figures_is_not_found(test_client: TestClient, calib_data: Path) -> None:
    _insert(None)

    assert _get(test_client).status_code == 404


@pytest.mark.parametrize("stored", ["missing.png", "../secret.png", "{outside}"])
def test_unreadable_file_is_not_found_without_naming_it(
    test_client: TestClient, calib_data: Path, stored: str
) -> None:
    _insert([stored.format(outside=calib_data.parent / "secret.png")])

    response = _get(test_client)

    assert response.status_code == 404
    assert response.json() == {"detail": "Figure file not found"}


def test_unknown_variant_is_rejected(test_client: TestClient, calib_data: Path) -> None:
    assert _get(test_client, params={"variant": "huge"}).status_code == 422


def test_list_accepts_500_rows_and_skips_counts_on_request(test_client: TestClient) -> None:
    _insert([])

    without_counts = test_client.get(
        "/task-results", headers=HEADERS, params={"limit": 500, "include_counts": "false"}
    )
    default = test_client.get("/task-results", headers=HEADERS)
    too_many = test_client.get("/task-results", headers=HEADERS, params={"limit": 501})

    assert without_counts.status_code == 200
    assert without_counts.json()["total"] == 1
    assert without_counts.json()["status_counts"] == {}
    assert default.json()["status_counts"] == {"completed": 1}
    assert too_many.status_code == 422


@pytest.mark.parametrize(("sort_order", "other"), [("desc", "asc"), ("asc", "desc")])
def test_list_cursor_works_only_in_its_own_order(
    test_client: TestClient, sort_order: str, other: str
) -> None:
    for task_id in ("task-1", "task-2"):
        _insert([], task_id=task_id)

    def page(**params: str) -> Any:
        return test_client.get("/task-results", headers=HEADERS, params={"limit": "1", **params})

    first = page(sort_order=sort_order).json()
    following = page(sort_order=sort_order, cursor=first["next_cursor"])
    reversed_order = page(sort_order=other, cursor=first["next_cursor"])

    assert following.status_code == 200
    listed = {item["task_id"] for item in first["items"] + following.json()["items"]}
    assert listed == {"task-1", "task-2"}
    assert reversed_order.status_code == 400
    assert reversed_order.json() == {"detail": "Invalid cursor"}
