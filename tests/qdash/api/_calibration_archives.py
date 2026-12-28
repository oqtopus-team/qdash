"""Build, alter, and post calibration archives in tests."""

import hashlib
import io
import json
import zipfile
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from qdash.api.services.project_import.archive import build_payload, write_archive
from qdash.common.utils.datetime import now
from qdash.datamodel.chip import ChipModel
from qdash.datamodel.project_import import ProjectImportSelectionModel
from qdash.datamodel.system_info import SystemInfoModel
from tests.qdash.api.routers._project_import import auth

TOPOLOGY = "square-lattice-mux-16"
PARAMETER = {
    "value": 5.0,
    "value_type": "float",
    "unit": "GHz",
    "error": 0.0,
    "calibrated_at": "2026-12-01T10:00:00+00:00",
    "execution_id": "exec-1",
    "task_id": "task-1",
    "description": "周波数",
}


def build_archive(topology_id: str | None = TOPOLOGY) -> bytes:
    """An archive of a small chip, built without a database."""
    payload = build_payload(
        chip=ChipModel(
            chip_id="chipA",
            username="alice",
            size=16,
            topology_id=topology_id,
            installed_at=now(),
            system_info=SystemInfoModel(),
        ),
        qubits={"0": {"f01": PARAMETER}, "1": {}},
        couplings={"0-1": {"fidelity": {"value": None}}},
        source_entities={"qubit:0:f01": "entity-1"},
    )
    return write_archive(
        payload,
        source_project_id="src",
        source_namespace="deployment-a",
        selection=ProjectImportSelectionModel(),
    )


def read_members(content: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    """The manifest and calibration data of an archive."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return (
            json.loads(archive.read("manifest.json")),
            json.loads(archive.read("calibration.json")),
        )


def pack(members: list[tuple[str | zipfile.ZipInfo, bytes]]) -> bytes:
    """A ZIP file with exactly these members, duplicates included."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


def altered(
    content: bytes,
    *,
    manifest: dict[str, Any] | None = None,
    change: Callable[[dict[str, Any]], object] | None = None,
) -> bytes:
    """The archive with manifest fields replaced and its data changed, checksum updated."""
    fields, calibration = read_members(content)
    if change is not None:
        change(calibration)
    data = json.dumps(calibration).encode()
    fields = {**fields, "payload_sha256": hashlib.sha256(data).hexdigest(), **(manifest or {})}
    return pack([("manifest.json", json.dumps(fields).encode()), ("calibration.json", data)])


def export(client: TestClient, *, user: str = "alice", **overrides: Any) -> bytes:
    response = client.post(
        "/projects/src/exports/calibration",
        headers=auth(f"{user}-token"),
        json={"chip_id": "chipA", **overrides},
    )
    assert response.status_code == 200, response.text
    return response.content


def upload(
    client: TestClient,
    content: bytes,
    *,
    user: str = "alice",
    project: str = "dst",
    options: dict[str, Any] | str | None = None,
) -> Any:
    encoded = options if options is None or isinstance(options, str) else json.dumps(options)
    return client.post(
        f"/projects/{project}/imports/archive/preview",
        headers=auth(f"{user}-token"),
        files={"file": ("chipA.qdash.zip", content, "application/zip")},
        data=None if encoded is None else {"options": encoded},
    )


def apply(client: TestClient, *, user: str = "alice", project: str = "dst", **body: object) -> Any:
    return client.post(
        f"/projects/{project}/imports/archive/apply", headers=auth(f"{user}-token"), json=body
    )


def repreview(client: TestClient, archive_id: str, **options: Any) -> dict[str, Any]:
    response = client.post(
        f"/projects/dst/imports/archive/preview/{archive_id}",
        headers=auth("alice-token"),
        json=options,
    )
    assert response.status_code == 200, response.text
    return response.json()


def import_archive(client: TestClient, content: bytes, **options: Any) -> dict[str, Any]:
    """Upload, preview, and import an archive with the previewed token."""
    preview = upload(client, content, options=options)
    assert preview.status_code == 200, preview.text
    response = apply(
        client,
        archive_id=preview.json()["archive_id"],
        preview_token=preview.json()["preview_token"],
        **options,
    )
    assert response.status_code == 201, response.text
    return response.json()
