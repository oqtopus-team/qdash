import logging
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

import plotly.graph_objects as go
import plotly.io as pio
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from qdash.api.app.error_handlers import register_error_handlers
from qdash.api.dependencies import get_manual_update_service
from qdash.api.lib.backend_manifest import (
    BackendManifest,
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.lib.errors import ConflictError
from qdash.api.lib.errors import ValidationError as InvalidRequestError
from qdash.api.lib.project import get_project_context_editor
from qdash.api.routers.calibration import router as calibration_router
from qdash.api.schemas.calibration import ManualParameterUpdateRequest
from qdash.api.services.backend_parameter_files import BackendParameterFiles
from qdash.api.services.calibration_github_service import CalibrationGitHubService
from qdash.api.services.file_service import FileService
from qdash.api.services.manual_update_service import ManualUpdateService
from qdash.common.config.path_resolver import to_portable_calib_data_paths
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.calibration.backend_apply_lease import BackendApplyLeaseDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument
from qdash.dbmodel.provenance.provenance import ActivityDocument, ParameterVersionDocument
from qdash.plugin_sdk import (
    ConfigSyncCapability,
    ConfigTreeSpec,
    ParameterYamlSyncSpec,
    SeedImportSpec,
)
from qdash.repository.backend_apply_lease import (
    BACKEND_APPLY_LEASE_TTL,
    BackendApplyLeaseLostError,
    LeaseHolder,
    MongoBackendApplyLeaseStore,
    ResourceClaim,
)
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    MongoCalibrationStateStore,
)
from qdash.repository.calibration_state import mongo as calibration_state_mongo
from qdash.repository.plugin_services import ensure_server_services
from qdash.repository.provenance import MongoParameterVersionRepository
from qdash_qubex.backend import QubexBackend


@pytest.fixture(autouse=True)
def disable_config_push(monkeypatch):
    monkeypatch.setattr(
        "qdash.api.services.calibration_github_service.config_github_credentials_available",
        lambda: False,
    )


def _request(**overrides: Any) -> ManualParameterUpdateRequest:
    values: dict[str, Any] = {
        "chip_id": "16Q",
        "qid": "4",
        "source_task_id": "source-task",
        "parameters": {"readout_frequency": {"value": 10.123, "unit": "GHz"}},
    }
    values.update(overrides)
    return ManualParameterUpdateRequest(**values)


def _source(**overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "task_id": "source-task",
        "name": "CheckResonatorSpectroscopy",
        "status": "completed",
        "chip_id": "16Q",
        "qid": "4",
        "output_parameter_names": ["resonator_frequency", "optimal_power", "readout_amplitude"],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_validate_source_accepts_completed_spectroscopy_result() -> None:
    service = ManualUpdateService()
    source = _source(status="completed")

    with patch(
        "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find_one"
    ) as find_one:
        find_one.return_value.run.return_value = source
        assert service._validate_source_task(_request(), "project") is source


def test_validate_source_accepts_failed_spectroscopy_result() -> None:
    service = ManualUpdateService()
    source = _source(status="failed")

    with patch(
        "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find_one"
    ) as find_one:
        find_one.return_value.run.return_value = source
        assert service._validate_source_task(_request(), "project") is source


@pytest.mark.parametrize("status", ["completed", "failed"])
@pytest.mark.parametrize("parameter", ["control_frequency", "coarse_control_amplitude"])
def test_validate_source_accepts_operational_parameters_for_qubit_spectroscopy(
    status: str, parameter: str
) -> None:
    service = ManualUpdateService()
    source = _source(
        name="CheckQubitSpectroscopy",
        status=status,
        output_parameter_names=["coarse_qubit_frequency", "f01_repr_db"],
    )
    request = _request(parameters={parameter: {"value": 0.5}})

    with patch(
        "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find_one"
    ) as find_one:
        find_one.return_value.run.return_value = source
        assert service._validate_source_task(request, "project") is source


@pytest.mark.parametrize(
    ("name", "parameter"),
    [
        ("CheckResonatorSpectroscopy", "resonator_frequency"),
        ("CheckResonatorSpectroscopy", "optimal_power"),
        ("CheckResonatorSpectroscopy", "control_frequency"),
        ("CheckQubitSpectroscopy", "coarse_qubit_frequency"),
        ("CheckQubitSpectroscopy", "qubit_frequency"),
        ("CheckQubitSpectroscopy", "anharmonicity"),
        ("CheckQubitSpectroscopy", "qubit_anharmonicity"),
        ("CheckQubitSpectroscopy", "readout_frequency"),
    ],
)
def test_validate_source_rejects_measured_and_diagnostic_parameters(
    name: str, parameter: str
) -> None:
    """Measured frequencies and diagnostics are never corrected by hand, even when the
    source result recorded them as its own outputs."""
    service = ManualUpdateService()
    source = _source(name=name, status="failed", output_parameter_names=[parameter])

    with (
        patch(
            "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find_one",
            **{"return_value.run.return_value": source},
        ),
        pytest.raises(HTTPException, match="not correctable"),
    ):
        service._validate_source_task(
            _request(parameters={parameter: {"value": 5.0, "unit": "GHz"}}),
            "project",
        )


@pytest.mark.parametrize(
    ("source", "detail"),
    [
        (_source(name="CheckT1"), "not supported"),
        (_source(chip_id="other"), "does not match"),
        (_source(qid="5"), "does not match"),
    ],
)
def test_validate_source_rejects_unrelated_task(source: SimpleNamespace, detail: str) -> None:
    service = ManualUpdateService()

    with (
        patch(
            "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find_one",
            **{"return_value.run.return_value": source},
        ),
        pytest.raises(HTTPException, match=detail),
    ):
        service._validate_source_task(_request(), "project")


def test_validate_source_rejects_unknown_parameter() -> None:
    service = ManualUpdateService()

    with (
        patch(
            "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find_one",
            **{"return_value.run.return_value": _source()},
        ),
        pytest.raises(HTTPException, match="not correctable"),
    ):
        service._validate_source_task(
            _request(parameters={"unsupported": {"value": 5.0, "unit": "GHz"}}),
            "project",
        )


@pytest.mark.parametrize("correction_point", [None, {"x": 9.95, "y": -25.0}])
def test_manual_update_requires_source_task(correction_point: dict[str, float] | None) -> None:
    values: dict[str, Any] = {
        "chip_id": "16Q",
        "qid": "4",
        "parameters": {"readout_frequency": {"value": 10.123, "unit": "GHz"}},
        "correction_point": correction_point,
    }
    with pytest.raises(ValidationError, match="source_task_id"):
        ManualParameterUpdateRequest(**values)


def test_persistence_failure_does_not_update_calibration_and_removes_artifacts(
    tmp_path: Path,
    init_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    png_path = tmp_path / "correction.png"
    json_path = tmp_path / "correction.json"
    png_path.touch()
    json_path.touch()

    calibration_state = Mock()
    activity = SimpleNamespace(activity_id="activity", status="running", ended_at=None, save=Mock())
    activity_repo = Mock()
    activity_repo.create_activity.return_value = activity
    param_version_repo = Mock()
    param_version_repo.create_version.return_value = SimpleNamespace(entity_id="entity")
    param_version_repo.get_by_task.return_value = []
    relation_repo = Mock()
    service = ManualUpdateService(
        calibration_state=calibration_state,
        activity_repo=activity_repo,
        param_version_repo=param_version_repo,
        relation_repo=relation_repo,
    )

    with (
        patch(
            "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.find_one",
            **{"return_value.run.return_value": _source(status="completed")},
        ),
        patch.object(
            service,
            "_save_correction_figure",
            return_value=([str(png_path)], [str(json_path)]),
        ),
        patch(
            "qdash.dbmodel.execution.task_result_history.TaskResultHistoryDocument.insert",
            side_effect=RuntimeError("persistence failed"),
        ),
        pytest.raises(RuntimeError, match="persistence failed"),
    ):
        service.update_parameters(_request(), "project", "tester")

    calibration_state.apply_parameters.assert_not_called()
    assert activity.status == "failed"
    assert not png_path.exists()
    assert not json_path.exists()


def test_save_correction_figure_persists_marker_artifacts(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    figure_dir = tmp_path / "fig"
    figure_dir.mkdir()
    source_path = figure_dir / "source.json"
    go.Figure(go.Heatmap(x=[9.9, 10.0], y=[-30.0, -20.0], z=[[1, 2], [3, 4]])).write_json(
        source_path
    )
    request = _request(correction_point={"x": 9.95, "y": -25.0})

    png_paths, json_paths = ManualUpdateService._save_correction_figure(
        source_doc=_source(json_figure_path=[str(source_path)]),  # ty: ignore[invalid-argument-type]
        request=request,
    )

    assert len(png_paths) == 1
    assert len(json_paths) == 1
    corrected = pio.from_json(Path(json_paths[0]).read_text(encoding="utf-8"))
    assert corrected.data[-1].name == "Manual correction"
    assert list(corrected.data[-1].x) == [9.95]
    assert list(corrected.data[-1].y) == [-25.0]


@pytest.mark.parametrize("stored", ["relative", "absolute"])
def test_a_correction_figure_is_read_and_removed_by_its_stored_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    source_path = tmp_path / "alice" / "fig" / "source.json"
    source_path.parent.mkdir(parents=True)
    go.Figure(go.Scatter(x=[1], y=[1])).write_json(source_path)
    path = str(source_path) if stored == "absolute" else "alice/fig/source.json"

    png_paths, json_paths = ManualUpdateService._save_correction_figure(
        source_doc=_source(json_figure_path=[path]),  # ty: ignore[invalid-argument-type]
        request=_request(correction_point={"x": 1.0, "y": 1.0}),
    )
    written = [Path(item) for item in (*png_paths, *json_paths)]
    assert written
    assert all(item.is_file() and item.is_absolute() for item in written)

    if stored == "relative":
        png_paths = to_portable_calib_data_paths(png_paths)
        json_paths = to_portable_calib_data_paths(json_paths)
    ManualUpdateService._remove_correction_artifacts(png_paths, json_paths)

    assert not any(item.exists() for item in written)
    assert source_path.exists()


@pytest.mark.parametrize("stored", ["absolute", "symlink", "traversal"])
def test_a_correction_never_reaches_files_outside_calibration_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    """Neither the source figure, the new figures, nor the rollback leaves the tree."""
    calib_data, outside = tmp_path / "calib_data", tmp_path / "outside"
    calib_data.mkdir()
    outside.mkdir()
    (calib_data / "linked").symlink_to(outside)
    monkeypatch.setenv("CALIB_DATA_PATH", str(calib_data))
    secret = outside / "source.json"
    go.Figure(go.Scatter(x=[1], y=[1])).write_json(secret)
    path = {
        "absolute": str(secret),
        "symlink": "linked/source.json",
        "traversal": "../outside/source.json",
    }[stored]

    with pytest.raises(HTTPException) as excinfo:
        ManualUpdateService._save_correction_figure(
            source_doc=_source(json_figure_path=[path]),  # ty: ignore[invalid-argument-type]
            request=_request(correction_point={"x": 1.0, "y": 1.0}),
        )
    ManualUpdateService._remove_correction_artifacts([path], [path])

    assert excinfo.value.status_code == 404
    assert list(outside.iterdir()) == [secret]


def _two_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """The active calibration data root, and another one files may be read from."""
    active, other = (tmp_path / "native").resolve(), (tmp_path / "container").resolve()
    active.mkdir()
    other.mkdir()
    monkeypatch.setattr("qdash.common.config.path_resolver.CALIB_DATA_BASE", other)
    monkeypatch.setenv("CALIB_DATA_PATH", str(active))
    return active, other


@pytest.mark.parametrize("dangling", [True, False])
def test_a_correction_is_not_written_through_a_symlinked_output_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dangling: bool
) -> None:
    calib_data, outside = tmp_path / "calib_data", tmp_path / "outside"
    figures = calib_data / "fig"
    figures.mkdir(parents=True)
    outside.mkdir()
    monkeypatch.setenv("CALIB_DATA_PATH", str(calib_data))
    go.Figure(go.Scatter(x=[1], y=[1])).write_json(figures / "source.json")
    for extension in ("json", "png"):
        target = outside / f"target.{extension}"
        if not dangling:
            target.write_text("untouched")
        (figures / f"ManualParameterEdit_4_0.{extension}").symlink_to(target)

    png_paths, json_paths = ManualUpdateService._save_correction_figure(
        source_doc=_source(json_figure_path=["fig/source.json"]),  # ty: ignore[invalid-argument-type]
        request=_request(correction_point={"x": 1.0, "y": 1.0}),
    )

    assert [Path(path).name for path in json_paths] == ["ManualParameterEdit_4_0_1.json"]
    assert all(not Path(path).is_symlink() for path in (*png_paths, *json_paths))
    assert [path.read_text() for path in outside.iterdir()] == (
        [] if dangling else ["untouched"] * 2
    )


def test_a_correction_of_a_figure_in_another_root_is_written_to_the_active_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    active, other = _two_roots(tmp_path, monkeypatch)
    source = other / "alice" / "fig" / "source.json"
    source.parent.mkdir(parents=True)
    go.Figure(go.Scatter(x=[1], y=[1])).write_json(source)

    _, json_paths = ManualUpdateService._save_correction_figure(
        source_doc=_source(json_figure_path=[str(source)]),  # ty: ignore[invalid-argument-type]
        request=_request(correction_point={"x": 1.0, "y": 1.0}),
    )

    assert [Path(path).parent for path in json_paths] == [active / "alice" / "fig"]
    assert list(source.parent.iterdir()) == [source]


def test_a_correction_is_refused_when_its_active_directory_links_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    active, other = _two_roots(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    (active / "fig").symlink_to(outside)
    (other / "fig").mkdir()
    source = other / "fig" / "source.json"
    go.Figure(go.Scatter(x=[1], y=[1])).write_json(source)

    with pytest.raises(HTTPException) as excinfo:
        ManualUpdateService._save_correction_figure(
            source_doc=_source(json_figure_path=[str(source)]),  # ty: ignore[invalid-argument-type]
            request=_request(correction_point={"x": 1.0, "y": 1.0}),
        )

    assert excinfo.value.status_code == 404
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("form", ["relative", "through-link", "absolute"])
def test_a_rollback_never_removes_a_file_of_another_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    active, other = _two_roots(tmp_path, monkeypatch)
    (other / "correction.png").touch()
    (active / "linked").symlink_to(other)
    path = {
        "relative": "correction.png",
        "through-link": "linked/correction.png",
        "absolute": str(other / "correction.png"),
    }[form]

    ManualUpdateService._remove_correction_artifacts([path], [])

    assert (other / "correction.png").exists()


@pytest.fixture
def manual_backend(tmp_path, init_db, monkeypatch):
    """Use real service/repository code with in-memory MongoDB and temporary YAML."""
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))
    monkeypatch.setattr(
        "qdash.api.services.backend_parameter_files.get_default_backend", lambda: "qubex"
    )
    ChipDocument(
        project_id="project",
        chip_id="16Q",
        username="tester",
        size=16,
        system_info=SystemInfoModel(),
    ).insert()
    QubitDocument(
        project_id="project",
        chip_id="16Q",
        qid="4",
        username="tester",
        data={"readout_frequency": {"value": 9.0, "unit": "GHz"}, "untouched": {"value": 7}},
        system_info=SystemInfoModel(),
    ).insert()
    params_dir = tmp_path / "16Q" / "params"
    params_dir.mkdir(parents=True)
    path = params_dir / "readout_frequency.yaml"
    path.write_text("# backend\ndata:\n  Q04: 9.0\n  Q05: 8.0\n")
    service = ManualUpdateService()
    # Source validation has dedicated tests; these tests exercise persistence.
    monkeypatch.setattr(service, "_validate_source_task", lambda request, project_id: _source())
    return service, path


@pytest.mark.parametrize("push_failure", [False, True])
def test_manual_edit_pushes_after_local_commit_and_keeps_values_on_failure(
    manual_backend,
    monkeypatch,
    push_failure,
):
    service, path = manual_backend
    monkeypatch.setattr(
        "qdash.api.services.calibration_github_service.config_github_credentials_available",
        lambda: True,
    )
    captured = []

    def publish(files, message, branch):
        assert _qubit_data()["readout_frequency"]["value"] == 10.123
        assert files == {"16Q/params/readout_frequency.yaml": path.read_bytes()}
        assert "manual-edit-" in message
        assert branch == "main"
        captured.append(files)
        TaskResultHistoryDocument.get_collection().update_one(
            {"name": "ManualParameterEdit"}, {"$set": {"note.concurrent_note": "keep me"}}
        )
        if push_failure:
            raise RuntimeError("remote unavailable")
        return "abc123"

    monkeypatch.setattr("qdash.api.services.calibration_github_service.push_config_files", publish)
    result = service.update_parameters(_request(), "project", "tester")
    assert len(captured) == 1
    assert result.github_sync.status == ("failed" if push_failure else "synced")
    assert _qubit_data()["readout_frequency"]["value"] == 10.123
    assert "10.123" in path.read_text()
    history = TaskResultHistoryDocument.find_one({"task_id": result.task_id}).run()
    assert history is not None
    assert history.status == "completed"
    assert history.note["github_sync"]["status"] == result.github_sync.status
    assert history.note["concurrent_note"] == "keep me"


@pytest.fixture
def pushes(monkeypatch):
    """GitHub publication enabled; collects the files of every push."""
    pushed: list[dict[str, bytes]] = []

    def push(files, _message, branch):
        assert branch == "main"
        pushed.append(files)
        return "abc123"

    service = "qdash.api.services.calibration_github_service"
    monkeypatch.setattr(f"{service}.config_github_credentials_available", lambda: True)
    monkeypatch.setattr(f"{service}.push_config_files", push)
    monkeypatch.setattr(f"{service}._SETTLE_SECONDS", 0.0)
    return pushed


CHECKOUT = ResourceClaim("config-repository", "exclusive")
READOUT_YAML = "16Q/params/readout_frequency.yaml"


def _take(claim: ResourceClaim, description: str = "another writer") -> object:
    return MongoBackendApplyLeaseStore().try_acquire(
        claim, LeaseHolder("other", description), BACKEND_APPLY_LEASE_TTL
    )


def _client(service: ManualUpdateService) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(calibration_router)
    app.dependency_overrides[get_manual_update_service] = lambda: service
    app.dependency_overrides[get_project_context_editor] = lambda: SimpleNamespace(
        project_id="project", user=SimpleNamespace(username="tester")
    )
    return TestClient(app)


@pytest.mark.parametrize("claim", [CHECKOUT, ResourceClaim("chip:16Q")], ids=["pull", "apply"])
def test_an_edit_of_files_in_use_is_an_http_409_and_records_nothing(
    manual_backend, monkeypatch, claim
):
    service, path = manual_backend
    before = path.read_text()
    monkeypatch.setattr("qdash.api.lib.backend_leases.REQUEST_WAIT_SECONDS", 0.0)
    _take(claim, "the backend apply of commit c-1")

    response = _client(service).patch("/calibrations/parameters", json=_request().model_dump())

    assert response.status_code == 409
    assert "commit c-1" in response.json()["detail"]
    assert path.read_text() == before
    assert _qubit_data()["readout_frequency"]["value"] == 9.0
    # A waiting edit must never show up as a completed one.
    assert TaskResultHistoryDocument.find_one({"name": "ManualParameterEdit"}).run() is None
    assert ActivityDocument.find_one({"task_name": "ManualParameterEdit"}).run() is None


def test_an_edit_keeps_the_checkout_until_its_publication(manual_backend, monkeypatch, pushes):
    """A checkout reset between the edit and its push would publish the older file."""
    service, path = manual_backend
    reset: list[object] = []

    def reset_the_checkout(_event: object) -> None:
        lease = _take(CHECKOUT)
        reset.append(lease)
        if lease is not None:
            path.write_text("data:\n  Q04: 9.0\n")

    monkeypatch.setattr("qdash.api.services.manual_update_service.emit_event", reset_the_checkout)

    result = service.update_parameters(_request(), "project", "tester")

    assert reset == [None]
    assert result.github_sync.status == "synced"
    assert [files.keys() for files in pushes] == [{READOUT_YAML}]
    assert b"Q04: 10.123" in pushes[0][READOUT_YAML]
    # Everything is free for the next writer.
    assert _take(CHECKOUT) is not None
    assert _take(ResourceClaim("chip:16Q")) is not None


def test_an_edit_whose_lease_was_taken_over_is_not_published(manual_backend, monkeypatch, pushes):
    service, _ = manual_backend

    def take_over(event: Any) -> None:
        [document] = BackendApplyLeaseDocument.find({"resource_key": "config-repository"}).run()
        MongoBackendApplyLeaseStore().release_holder(document.shared[0].holder_id)
        assert _take(CHECKOUT) is not None

    monkeypatch.setattr("qdash.api.services.manual_update_service.emit_event", take_over)

    result = service.update_parameters(_request(), "project", "tester")

    assert result.github_sync.status == "failed"
    assert pushes == []


def test_a_starting_session_cannot_slip_an_older_value_into_a_publication(
    manual_backend, monkeypatch, pushes
):
    """It shares the checkout and read the calibration before the edit committed."""
    service, path = manual_backend
    # The session's params updater reads its settings through them.
    ensure_server_services()
    session = QubexBackend(
        {
            "project_id": "project",
            "chip_id": "16Q",
            "qids": ["4"],
            "params_dir": str(path.parent),
        }
    )
    read = threading.Event()
    committed = threading.Event()
    written = threading.Event()
    published = threading.Event()
    reads: list[float] = []

    class Provider:
        def get_qubit_calibration_data(self, _qid: str) -> dict[str, Any]:
            if reads:
                # The session wrote what it had read; it reads again only after the push.
                written.set()
                assert published.wait(10)
            data = dict(_qubit_data())
            reads.append(data["readout_frequency"]["value"])
            if len(reads) == 1:
                read.set()
                assert committed.wait(10)
            return data

        def get_coupling_calibration_data(self, _qid: str) -> dict[str, Any]:
            return {}

    session.bind_calibration_data_provider(cast("Any", Provider()))
    thread = threading.Thread(target=session.sync_params_before_connect, kwargs={"chip_id": "16Q"})

    def let_the_session_write(_event: object) -> None:
        # Between the commit of the edit and its publication.
        assert _take(ResourceClaim("config-repository", "shared")) is not None
        committed.set()
        assert written.wait(10)
        assert "Q04: 9.0" in path.read_text()

    monkeypatch.setattr(
        "qdash.api.services.manual_update_service.emit_event", let_the_session_write
    )
    thread.start()
    assert read.wait(10)

    result = service.update_parameters(_request(), "project", "tester")
    published.set()
    thread.join(10)

    assert result.github_sync.status == "synced"
    assert b"Q04: 10.123" in pushes[0][READOUT_YAML]
    assert reads[0] == 9.0
    assert "Q04: 10.123" in path.read_text()


def _replace_holder(path: Path) -> None:
    """The edit's leases expire, and another operation takes over and accepts 11.5."""
    [document] = BackendApplyLeaseDocument.find({"resource_key": "chip:16Q"}).run()
    MongoBackendApplyLeaseStore().release_holder(document.holder_id)
    assert _take(ResourceClaim("chip:16Q")) is not None
    _store(11.5)
    path.write_text("data:\n  Q04: 11.5\n")


def _assert_refused_edit_left(stored: float) -> None:
    assert _qubit_data()["readout_frequency"]["value"] == stored
    history = TaskResultHistoryDocument.find_one({"name": "ManualParameterEdit"}).run()
    assert history is not None
    assert history.status == "failed"


def test_an_edit_never_writes_after_another_holder_replaced_it(manual_backend, monkeypatch, pushes):
    service, path = manual_backend
    records = service._task_result_records
    insert = records.insert

    def insert_then_expire(record: Any) -> None:
        insert(record)
        _replace_holder(path)

    monkeypatch.setattr(records, "insert", insert_then_expire)
    # The files are not even written for a moment.
    monkeypatch.setattr(
        BackendParameterFiles, "updated", Mock(side_effect=AssertionError("wrote the files"))
    )

    with pytest.raises(ConflictError, match=r"taken over.*not stored") as refused:
        service.update_parameters(_request(), "project", "tester")

    assert refused.value.status_code == 409
    assert "Q04: 11.5" in path.read_text()
    _assert_refused_edit_left(11.5)
    assert pushes == []


def _save_on_config_page(path: Path, content: str) -> None:
    """The leases of the current holder expire, and a save on the Config page follows."""
    [document] = BackendApplyLeaseDocument.find({"resource_key": "chip:16Q"}).run()
    MongoBackendApplyLeaseStore().release_holder(document.holder_id)
    root = path.parents[2]
    FileService(config_base_path=root, lease_checkout=True).save_file_content(
        path.relative_to(root).as_posix(), content
    )


def _during_update(monkeypatch, call: int, action: Callable[[], None]) -> None:
    """Run ``action`` once the ``call``-th update wrote the files, before the caller goes on."""
    updated = BackendParameterFiles.updated
    calls: list[object] = []

    @contextmanager
    def update_then_act(files: BackendParameterFiles, parameters: Any, resources: Any) -> Any:
        with updated(files, parameters, resources):
            calls.append(parameters)
            if len(calls) == call:
                action()
            yield

    monkeypatch.setattr(BackendParameterFiles, "updated", update_then_act)


@pytest.mark.parametrize("saved", [11.5, 10.123], ids=["another value", "the same value"])
@pytest.mark.parametrize("failure", ["lease", "database"])
def test_a_refused_edit_never_reverts_the_save_of_a_new_holder(
    manual_backend, monkeypatch, pushes, saved, failure
):
    """The save does not wait for the backend's file locks, so it can land between the writes."""
    service, path = manual_backend
    content = f"data:\n  Q04: {saved}\n"

    def save() -> None:
        _save_on_config_page(path, content)

    if failure == "lease":
        _during_update(monkeypatch, 1, save)
        expected: type[Exception] = ConflictError
    else:

        def save_then_fail(*_args: Any) -> None:
            save()
            raise RuntimeError("db down")

        monkeypatch.setattr(service, "_persist_calibration_values", save_then_fail)
        expected = RuntimeError

    with pytest.raises(expected):
        service.update_parameters(_request(), "project", "tester")

    assert path.read_text() == content
    _assert_refused_edit_left(9.0)
    assert pushes == []


@pytest.mark.parametrize("failure", ["lost lease", "other error"])
def test_a_failed_update_is_not_reverted_when_the_leases_cannot_be_confirmed(
    manual_backend, failure
):
    """MongoDB is unavailable, so a new holder may have written the files unnoticed."""
    _, path = manual_backend
    files = BackendParameterFiles.find(
        project_id="project",
        chip_id="16Q",
        qid="4",
        parameters={"readout_frequency": {"value": 10.123}},
    )
    assert files is not None
    resources = Mock(renew=Mock(side_effect=OSError("MongoDB is unavailable")))
    error: Exception = (
        BackendApplyLeaseLostError("chip:16Q")
        if failure == "lost lease"
        else RuntimeError("history failed")
    )
    saved = "data:\n  Q04: 11.5\n"

    def fail_after_a_save() -> None:
        with files.updated({"readout_frequency": {"value": 10.123}}, resources):
            path.write_text(saved)
            raise error

    with pytest.raises(type(error)) as raised:
        fail_after_a_save()

    assert raised.value is error
    assert path.read_text() == saved
    # A lost lease is conclusive, so it is not even checked again.
    assert resources.renew.call_count == (0 if failure == "lost lease" else 1)


def test_a_publication_never_reverts_the_save_of_a_new_holder(manual_backend, monkeypatch, pushes):
    service, path = manual_backend
    content = "data:\n  Q04: 11.5\n"
    _during_update(monkeypatch, 2, lambda: _save_on_config_page(path, content))

    result = service.update_parameters(_request(), "project", "tester")

    assert result.github_sync.status == "failed"
    assert path.read_text() == content
    assert pushes == []


def test_a_publication_that_lost_its_lease_after_the_last_check_does_not_push(
    manual_backend, monkeypatch, pushes
):
    service, path = manual_backend
    stored = CalibrationGitHubService._stored
    reads: list[object] = []

    def read_then_expire(github: CalibrationGitHubService, files: Any, names: list[str]) -> Any:
        parameters = stored(github, files, names)
        reads.append(parameters)
        if len(reads) == 2:
            _replace_holder(path)
        return parameters

    monkeypatch.setattr(CalibrationGitHubService, "_stored", read_then_expire)

    result = service.update_parameters(_request(), "project", "tester")

    assert len(reads) == 2
    assert result.github_sync.status == "failed"
    assert pushes == []


def _store(value: float) -> None:
    MongoCalibrationStateStore().apply_parameters(
        CalibrationTarget("project", "16Q", "4", "qubit"),
        {"readout_frequency": {"value": value}},
        CalibrationWriteOptions(username="bob", source="workflow"),
    )


@pytest.mark.parametrize("stored", [10.123, 11.5], ids=["unchanged", "newer"])
def test_a_retry_publishes_the_stored_value_not_what_the_file_holds(manual_backend, pushes, stored):
    """The file was reset to an older commit, or a later run stored a newer value."""
    service, path = manual_backend
    result = service.update_parameters(_request(), "project", "tester")
    pushes.clear()
    path.write_text("data:\n  Q04: 8.8\n")
    if stored != 10.123:
        _store(stored)
    count = TaskResultHistoryDocument.find_all().count()

    sync = service.retry_github_sync(result.task_id, "project")

    assert sync.status == "synced"
    assert f"Q04: {stored}".encode() in pushes[0][READOUT_YAML]
    assert pushes[0][READOUT_YAML] == path.read_bytes()
    assert TaskResultHistoryDocument.find_all().count() == count
    assert _qubit_data()["readout_frequency"]["value"] == stored
    with pytest.raises(HTTPException, match="not found"):
        service.retry_github_sync(result.task_id, "other-project")
    assert len(pushes) == 1


def test_a_retry_after_the_parameter_was_deleted_publishes_nothing(manual_backend, pushes):
    service, _ = manual_backend
    result = service.update_parameters(_request(), "project", "tester")
    pushes.clear()
    service.delete_parameter(
        chip_id="16Q",
        qid="4",
        parameter_name="readout_frequency",
        project_id="project",
        username="tester",
    )

    assert service.retry_github_sync(result.task_id, "project").status == "failed"
    assert pushes == []


def test_a_retry_never_publishes_a_value_that_is_rolled_back(manual_backend, monkeypatch, pushes):
    service, path = manual_backend
    result = service.update_parameters(_request(), "project", "tester")
    pushes.clear()
    during: list[str] = []

    def retry_then_fail(*_args: Any, **_kwargs: Any) -> None:
        if not during:
            during.append(service.retry_github_sync(result.task_id, "project").status)
        raise RuntimeError("history failed")

    monkeypatch.setattr(
        calibration_state_mongo, "create_qubit_history_at_revision", retry_then_fail
    )
    with pytest.raises(RuntimeError, match="history failed"):
        _store(99.0)

    assert during == ["failed"]
    assert pushes == []
    assert "99" not in path.read_text()


def test_a_backend_outside_the_checkout_leases_only_its_chip():
    files = BackendParameterFiles(
        manifest=BackendManifest(
            name="lab",
            capabilities=(
                ConfigTreeSpec(root_resolver=lambda: Path("tree")),
                ConfigSyncCapability(supports_sync=False),
            ),
        ),
        config_base=Path("tree"),
        project_id="project",
        chip_id="16Q",
        qid="4",
        file_names=frozenset({"readout_frequency.yaml"}),
    )
    assert files.claims() == (ResourceClaim("chip:16Q"),)


def test_disabled_github_never_pushes_even_with_credentials(manual_backend, monkeypatch):
    service, _ = manual_backend
    result = service.update_parameters(_request(), "project", "tester")
    monkeypatch.setattr(
        "qdash.api.services.calibration_github_service.config_github_credentials_available",
        lambda: True,
    )
    monkeypatch.setattr(
        "qdash.common.config.loader.ConfigLoader.load_workflow",
        lambda: {"github": {"enabled": False}},
    )
    with patch("qdash.api.services.calibration_github_service.push_config_files") as push:
        assert service.retry_github_sync(result.task_id, "project").status == "disabled"
    push.assert_not_called()


@pytest.fixture
def lab_backend(request, tmp_path, init_db, monkeypatch):
    """A non-Qubex backend that syncs its own params files through manifest hooks.

    Parametrize indirectly with ``"seed_import"`` to place the chip's parameter files
    through a ``SeedImportSpec.params_dir_resolver`` instead of ``<chip>/params``.
    """
    calls: list[tuple[Any, ...]] = []

    def names(parameters: dict[str, Any]) -> set[str]:
        return {f"{name}.txt" for name in parameters if name == "readout_frequency"}

    @contextmanager
    def apply(
        params_dir: Path, qid: str, label: str, parameters: dict[str, Any]
    ) -> Generator[None]:
        calls.append((params_dir, qid, label, sorted(parameters)))
        target = params_dir / "readout_frequency.txt"
        original = target.read_text()
        target.write_text(f"{label}={parameters['readout_frequency']['value']}\n")
        try:
            yield
        except BaseException:
            target.write_text(original)
            raise

    def qubex_must_not_run(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a custom backend's manifest must not reach qdash_qubex")

    monkeypatch.setattr(
        "qdash_qubex.config.params_updater.YamlParamsUpdater.applied", qubex_must_not_run
    )
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater.resolve_param_yaml_file_names", qubex_must_not_run
    )
    monkeypatch.setenv("DEFAULT_BACKEND", "my_lab")
    monkeypatch.setattr(
        "qdash.api.services.backend_parameter_files.get_default_backend", lambda: "my_lab"
    )
    tree = tmp_path / "lab-tree"
    capabilities: tuple[Any, ...] = (
        ConfigTreeSpec(root_resolver=lambda: tree),
        ParameterYamlSyncSpec(file_names_resolver=names, applier=apply),
    )
    if getattr(request, "param", None) == "seed_import":
        params_dir = tree / "chips" / "16Q" / "calibration"
        capabilities = (
            *capabilities,
            SeedImportSpec(
                params_dir_resolver=lambda base, chip_id: base / "chips" / chip_id / "calibration",
                parameter_lister=lambda _params_dir: [],
                parameter_reader=lambda _params_dir, _name: None,
                qid_parser=lambda _label: None,
            ),
        )
    else:
        params_dir = tree / "16Q" / "params"
    register_backend_manifest(BackendManifest(name="my_lab", capabilities=capabilities))
    ChipDocument(
        project_id="project",
        chip_id="16Q",
        username="tester",
        size=16,
        system_info=SystemInfoModel(),
    ).insert()
    QubitDocument(
        project_id="project",
        chip_id="16Q",
        qid="4",
        username="tester",
        data={"readout_frequency": {"value": 9.0, "unit": "GHz"}},
        system_info=SystemInfoModel(),
    ).insert()
    params_dir.mkdir(parents=True)
    path = params_dir / "readout_frequency.txt"
    path.write_text("Q04=9.0\n")
    service = ManualUpdateService()
    monkeypatch.setattr(service, "_validate_source_task", lambda request, project_id: _source())
    yield service, path, calls
    clear_backend_manifest_cache()


def test_custom_backend_syncs_its_params_through_manifest_hooks(lab_backend, monkeypatch):
    service, path, calls = lab_backend
    monkeypatch.setattr(
        "qdash.api.services.calibration_github_service.config_github_credentials_available",
        lambda: True,
    )
    push = Mock(return_value="abc123")
    monkeypatch.setattr("qdash.api.services.calibration_github_service.push_config_files", push)

    result = service.update_parameters(_request(), "project", "tester")

    # Once for the edit and once for the snapshot its publication takes.
    assert calls == [(path.parent, "4", "Q04", ["readout_frequency"])] * 2
    assert path.read_text() == "Q04=10.123\n"
    assert _qubit_data()["readout_frequency"]["value"] == 10.123
    assert result.github_sync.status == "synced"
    assert push.call_args.args[0] == {"16Q/params/readout_frequency.txt": b"Q04=10.123\n"}


@pytest.mark.parametrize("lab_backend", ["seed_import"], indirect=True)
def test_custom_backend_writes_and_publishes_its_resolved_params_directory(
    lab_backend, monkeypatch
):
    service, path, calls = lab_backend
    monkeypatch.setattr(
        "qdash.api.services.calibration_github_service.config_github_credentials_available",
        lambda: True,
    )
    push = Mock(return_value="abc123")
    monkeypatch.setattr("qdash.api.services.calibration_github_service.push_config_files", push)

    result = service.update_parameters(_request(), "project", "tester")

    # Once for the edit and once for the snapshot its publication takes.
    assert calls == [(path.parent, "4", "Q04", ["readout_frequency"])] * 2
    assert path.read_text() == "Q04=10.123\n"
    assert result.github_sync.status == "synced"
    assert push.call_args.args[0] == {
        "chips/16Q/calibration/readout_frequency.txt": b"Q04=10.123\n"
    }


def test_custom_backend_restores_its_params_when_the_database_write_fails(lab_backend, monkeypatch):
    service, path, _ = lab_backend
    monkeypatch.setattr(
        service, "_persist_calibration_values", Mock(side_effect=RuntimeError("db down"))
    )

    with pytest.raises(RuntimeError, match="db down"):
        service.update_parameters(_request(), "project", "tester")

    assert path.read_text() == "Q04=9.0\n"
    assert _qubit_data()["readout_frequency"]["value"] == 9.0


def _qubit_data():
    qubit = QubitDocument.find_one({"project_id": "project", "chip_id": "16Q", "qid": "4"}).run()
    assert qubit is not None
    return qubit.data


def test_manual_update_persists_yaml_and_database(manual_backend):
    from ruamel.yaml import YAML

    service, path = manual_backend
    result = service.update_parameters(_request(), "project", "tester")

    assert _qubit_data()["readout_frequency"]["value"] == 10.123
    assert _qubit_data()["untouched"] == {"value": 7}
    assert YAML().load(path.read_text())["data"] == {"Q04": 10.123, "Q05": 8.0}
    history = TaskResultHistoryDocument.find_one({"task_id": result.task_id}).run()
    assert history is not None
    assert history.status == "completed"


def test_delete_parameter_removes_only_current_value_and_records_history(manual_backend):
    service, _ = manual_backend

    with patch.object(MongoParameterVersionRepository, "invalidate_current") as invalidate_current:
        result = service.delete_parameter(
            chip_id="16Q",
            qid="4",
            parameter_name="readout_frequency",
            project_id="project",
            username="tester",
        )

    assert result.deleted is True
    assert result.parameter_name == "readout_frequency"
    invalidate_current.assert_called_once_with(
        project_id="project",
        parameter_name="readout_frequency",
        qid="4",
        chip_id="16Q",
    )
    assert _qubit_data() == {"untouched": {"value": 7}}
    history = QubitHistoryDocument.find_one(
        {"project_id": "project", "chip_id": "16Q", "qid": "4"}
    ).run()
    assert history is not None
    assert history.data == {"untouched": {"value": 7}}


def test_delete_parameter_keeps_the_other_chip_current(manual_backend):
    service, _ = manual_backend
    for chip_id in ("16Q", "64Q"):
        ParameterVersionDocument(
            entity_id=f"readout_frequency:4:{chip_id}:task",
            parameter_name="readout_frequency",
            qid="4",
            value=9.0,
            version=1,
            execution_id=chip_id,
            task_id="task",
            project_id="project",
            chip_id=chip_id,
        ).insert()

    service.delete_parameter(
        chip_id="16Q",
        qid="4",
        parameter_name="readout_frequency",
        project_id="project",
        username="tester",
    )

    current = ParameterVersionDocument.find({"project_id": "project", "valid_until": None}).run()
    assert [version.chip_id for version in current] == ["64Q"]


def test_get_manual_edits_filters_by_chip(manual_backend):
    service, _ = manual_backend
    for chip_id, value in (("16Q", 1.0), ("64Q", 2.0)):
        ParameterVersionDocument(
            entity_id=f"readout_frequency:4:manual-{chip_id}:task",
            parameter_name="readout_frequency",
            qid="4",
            value=value,
            version=1,
            execution_id=f"manual-{chip_id}",
            task_id="task",
            task_name="ManualParameterEdit",
            project_id="project",
            chip_id=chip_id,
        ).insert()

    edits = service.get_manual_edits("project", "4", chip_id="64Q")

    assert [(edit.parameter_name, edit.value) for edit in edits.edits] == [
        ("readout_frequency", 2.0)
    ]


def test_delete_parameter_returns_not_found_without_changing_data(manual_backend):
    service, _ = manual_backend

    with pytest.raises(HTTPException, match="Parameter missing not found") as exc_info:
        service.delete_parameter(
            chip_id="16Q",
            qid="4",
            parameter_name="missing",
            project_id="project",
            username="tester",
        )

    assert exc_info.value.status_code == 404
    assert "readout_frequency" in _qubit_data()


def test_spectroscopy_correction_also_updates_yaml(manual_backend):
    service, path = manual_backend
    result = service.update_parameters(_request(), "project", "tester")
    assert "10.123" in path.read_text()
    history = TaskResultHistoryDocument.find_one({"task_id": result.task_id}).run()
    assert history is not None
    assert history.source_task_id == "source-task"


def test_yaml_failure_does_not_update_database(manual_backend):
    service, _path = manual_backend
    with (
        patch(
            "qdash_qubex.config.params_updater.YamlParamsUpdater._update_yaml",
            side_effect=OSError("write failed"),
        ),
        pytest.raises(OSError, match="write failed"),
    ):
        service.update_parameters(_request(), "project", "tester")
    assert _qubit_data()["readout_frequency"]["value"] == 9.0
    history = TaskResultHistoryDocument.find_one({"name": "ManualParameterEdit"}).run()
    assert history is not None
    assert history.status == "failed"


@pytest.mark.parametrize(
    "parameters",
    [
        {"readout_frequency": {"value": float("nan")}},
        {"readout_frequency": {"value": float("inf")}},
        {"readout_frequency": {"value": "NaN"}},
        {"readout_frequency": {"value": "1e9999"}},
        {"readout_frequency": {"value": True}},
        {"readout_frequency": {"value": [True, "NaN"]}},
        {"readout_frequency": {"value": {"nested": True}}},
        {"readout_frequency": {"value": 10.1, "error": [0.1]}},
        {},
    ],
    ids=repr,
)
def test_an_invalid_or_empty_edit_is_refused_before_any_write(
    manual_backend, monkeypatch, parameters
):
    service, path = manual_backend
    before = path.read_bytes()
    events: list[Any] = []
    monkeypatch.setattr("qdash.api.services.manual_update_service.emit_event", events.append)

    with pytest.raises(InvalidRequestError) as refused:
        service.update_parameters(_request(parameters=parameters), "project", "tester")

    assert refused.value.status_code == 400
    assert path.read_bytes() == before
    assert _qubit_data()["readout_frequency"]["value"] == 9.0
    assert TaskResultHistoryDocument.find_one({"name": "ManualParameterEdit"}).run() is None
    assert ActivityDocument.find_one({"task_name": "ManualParameterEdit"}).run() is None
    assert events == []


def test_an_invalid_edit_is_an_http_400(manual_backend):
    service, _ = manual_backend
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(calibration_router)
    app.dependency_overrides[get_manual_update_service] = lambda: service
    app.dependency_overrides[get_project_context_editor] = lambda: SimpleNamespace(
        project_id="project", user=SimpleNamespace(username="tester")
    )
    request = _request(parameters={"readout_frequency": {"value": True}})

    response = TestClient(app).patch("/calibrations/parameters", json=request.model_dump())

    assert response.status_code == 400
    assert "readout_frequency" in response.json()["detail"]


@pytest.mark.parametrize("missing", [False, True])
def test_database_failure_restores_yaml(manual_backend, missing):
    service, path = manual_backend
    before = path.read_bytes()
    if missing:
        path.unlink()
    with (
        patch.object(
            service._calibration_state, "apply_parameters", side_effect=RuntimeError("DB failed")
        ),
        pytest.raises(RuntimeError, match="DB failed"),
    ):
        service.update_parameters(_request(), "project", "tester")
    if missing:
        assert not path.exists()
    else:
        assert path.read_bytes() == before
    assert _qubit_data()["readout_frequency"]["value"] == 9.0


def test_manual_update_creates_missing_yaml(manual_backend):
    from ruamel.yaml import YAML

    service, path = manual_backend
    path.unlink()
    result = service.update_parameters(_request(), "project", "tester")
    assert YAML().load(path.read_text()) == {"data": {"Q04": 10.123}}
    assert _qubit_data()["readout_frequency"]["value"] == 10.123
    history = TaskResultHistoryDocument.find_one({"task_id": result.task_id}).run()
    assert history is not None
    assert history.status == "completed"


def test_failure_after_database_write_restores_database_and_yaml(manual_backend):
    service, path = manual_backend
    before = path.read_bytes()
    with (
        patch.object(
            calibration_state_mongo,
            "create_qubit_history_at_revision",
            side_effect=RuntimeError("history failed"),
        ),
        pytest.raises(RuntimeError, match="history failed"),
    ):
        service.update_parameters(
            _request(
                parameters={
                    "readout_frequency": {"value": 10.123},
                    "new_diagnostic": {"value": 2},
                },
            ),
            "project",
            "tester",
        )
    assert path.read_bytes() == before
    assert _qubit_data() == {
        "readout_frequency": {"value": 9.0, "unit": "GHz"},
        "untouched": {"value": 7},
    }


def test_database_only_parameter_does_not_require_yaml(manual_backend):
    service, path = manual_backend
    path.unlink()
    service.update_parameters(
        _request(parameters={"coarse_control_amplitude": {"value": 0.42}}),
        "project",
        "tester",
    )
    assert _qubit_data()["coarse_control_amplitude"]["value"] == 0.42


def test_foreign_project_cannot_change_yaml(manual_backend):
    service, path = manual_backend
    before = path.read_bytes()
    with pytest.raises(HTTPException, match="Chip not found"):
        service.update_parameters(_request(), "other-project", "tester")
    assert path.read_bytes() == before


def test_chip_path_traversal_cannot_change_yaml(manual_backend):
    service, path = manual_backend
    before = path.read_bytes()
    with pytest.raises(HTTPException, match="Invalid chip ID"):
        service.update_parameters(_request(chip_id="../16Q"), "project", "tester")
    assert path.read_bytes() == before


@pytest.mark.parametrize("history_failure", [False, True])
def test_coupling_update_and_rollback_use_coupling_label(manual_backend, history_failure):
    from ruamel.yaml import YAML

    service, qubit_path = manual_backend
    CouplingDocument(
        project_id="project",
        chip_id="16Q",
        qid="4-5",
        username="tester",
        data={"zx90_gate_fidelity": {"value": 0.9}},
        system_info=SystemInfoModel(),
    ).insert()
    path = qubit_path.parent / "zx90_gate_fidelity.yaml"
    path.write_text("data:\n  Q04-Q05: 0.9\n")
    request = _request(
        qid="4-5",
        parameters={"zx90_gate_fidelity": {"value": 0.99}},
    )
    if history_failure:
        with (
            patch.object(
                calibration_state_mongo,
                "create_coupling_history_at_revision",
                side_effect=RuntimeError("history failed"),
            ),
            pytest.raises(RuntimeError, match="history failed"),
        ):
            service.update_parameters(request, "project", "tester")
    else:
        service.update_parameters(request, "project", "tester")
    expected = 0.9 if history_failure else 0.99
    coupling = CouplingDocument.find_one(
        {"project_id": "project", "chip_id": "16Q", "qid": "4-5"}
    ).run()
    assert coupling is not None
    assert coupling.data["zx90_gate_fidelity"]["value"] == expected
    assert YAML().load(path.read_text())["data"] == {"Q04-Q05": expected}


@pytest.mark.parametrize("failure", ["yaml", "database"])
def test_a_failed_edit_records_no_parameter_version(manual_backend, failure):
    service, _path = manual_backend
    target = (
        patch(
            "qdash_qubex.config.params_updater.YamlParamsUpdater._update_yaml",
            side_effect=OSError("write failed"),
        )
        if failure == "yaml"
        else patch.object(
            service._calibration_state, "apply_parameters", side_effect=RuntimeError("DB failed")
        )
    )
    with (
        target,
        patch.object(service._param_version_repo, "create_version") as create_version,
        patch.object(service._relation_repo, "create_relation") as create_relation,
        pytest.raises((OSError, RuntimeError)),
    ):
        service.update_parameters(_request(), "project", "tester")

    create_version.assert_not_called()
    create_relation.assert_not_called()
    assert ParameterVersionDocument.find_one({"qid": "4"}).run() is None


def test_a_committed_edit_becomes_the_current_parameter_version(manual_backend):
    service, _path = manual_backend

    result = service.update_parameters(_request(), "project", "tester")

    version = ParameterVersionDocument.find_one(
        {"qid": "4", "parameter_name": "readout_frequency", "task_id": result.task_id}
    ).run()
    assert version is not None
    assert version.valid_until is None


@pytest.mark.parametrize("failing", ["create_version", "create_relation"])
def test_a_provenance_failure_keeps_the_committed_edit(
    manual_backend, tmp_path, monkeypatch, caplog, failing
):
    service, path = manual_backend
    png_path = tmp_path / "correction.png"
    json_path = tmp_path / "correction.json"
    png_path.touch()
    json_path.touch()
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    monkeypatch.setattr(
        service,
        "_save_correction_figure",
        lambda *_args, **_kwargs: (
            [str(png_path)],
            [str(json_path)],
        ),
    )
    events: list[Any] = []
    monkeypatch.setattr("qdash.api.services.manual_update_service.emit_event", events.append)
    repo = service._relation_repo if failing == "create_relation" else service._param_version_repo
    monkeypatch.setattr(repo, failing, Mock(side_effect=RuntimeError("provenance down")))

    with caplog.at_level(logging.ERROR, logger="qdash.api.services.manual_update_service"):
        result = service.update_parameters(_request(), "project", "tester")

    assert _qubit_data()["readout_frequency"]["value"] == 10.123
    assert "Q04: 10.123" in path.read_text()
    task_result = TaskResultHistoryDocument.find_one({"task_id": result.task_id}).run()
    assert task_result is not None
    assert task_result.status != "failed"
    assert task_result.figure_path == ["correction.png"]
    assert task_result.json_figure_path == ["correction.json"]
    activity = ActivityDocument.find_one({"activity_id": result.provenance_activity_id}).run()
    assert activity is not None
    assert activity.status == "completed"
    assert png_path.exists()
    assert json_path.exists()
    assert [event.source for event in events] == ["manual_edit"]
    assert "recording its provenance failed" in caplog.text


def test_an_activity_completion_failure_keeps_the_committed_edit(
    manual_backend, tmp_path, monkeypatch, caplog
):
    service, path = manual_backend
    png_path = tmp_path / "correction.png"
    json_path = tmp_path / "correction.json"
    png_path.touch()
    json_path.touch()
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    monkeypatch.setattr(
        service,
        "_save_correction_figure",
        lambda *_args, **_kwargs: ([str(png_path)], [str(json_path)]),
    )
    events: list[Any] = []
    monkeypatch.setattr("qdash.api.services.manual_update_service.emit_event", events.append)
    original_save = ActivityDocument.save

    def save(self: ActivityDocument, *args: Any, **kwargs: Any) -> Any:
        if self.status == "completed":
            raise RuntimeError("activity store down")
        return original_save(self, *args, **kwargs)

    monkeypatch.setattr(ActivityDocument, "save", save)

    with caplog.at_level(logging.ERROR, logger="qdash.api.services.manual_update_service"):
        result = service.update_parameters(_request(), "project", "tester")

    assert _qubit_data()["readout_frequency"]["value"] == 10.123
    assert "Q04: 10.123" in path.read_text()
    task_result = TaskResultHistoryDocument.find_one({"task_id": result.task_id}).run()
    assert task_result is not None
    assert task_result.status == "completed"
    assert task_result.figure_path == ["correction.png"]
    assert task_result.json_figure_path == ["correction.json"]
    assert png_path.exists()
    assert json_path.exists()
    assert [event.source for event in events] == ["manual_edit"]
    assert "marking its activity completed failed" in caplog.text
