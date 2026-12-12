"""A deployment on a backend QDash has no built-in knowledge of runs on MongoDB alone.

Every test sets ``DEFAULT_BACKEND`` to ``my_backend``, a lab adapter with no Qubex
configuration tree, and checks that the API neither reads nor writes Qubex files and
applies none of Qubex's rules.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from qdash.api.schemas.calibration import (
    ManualParameterUpdateRequest,
    SeedImportRequest,
    SeedImportSource,
)
from qdash.api.schemas.task_file import TaskInfo
from qdash.api.services import calibration_pipeline_service, source_access_service
from qdash.api.services.calibration_pipeline_service import CalibrationPipelineService
from qdash.api.services.catalog_task_run import run_catalog_task
from qdash.api.services.chip import ChipConfigSetup
from qdash.api.services.manual_round_checks import load_chip_round_model
from qdash.api.services.manual_update_service import ManualUpdateService
from qdash.api.services.seed_import_service import SeedImportService
from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.qubit import QubitDocument

if TYPE_CHECKING:
    from qdash.api.schemas.calibration_pipeline import PipelineProblem

BACKEND = "my_backend"


@pytest.fixture(autouse=True)
def database_only_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", BACKEND)


@pytest.fixture
def config_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A mounted Qubex tree the backend must leave alone."""
    root = tmp_path / "qubex-config"
    (root / "chip-1" / "params").mkdir(parents=True)
    (root / "chip-1" / "params" / "control_frequency.yaml").write_text(
        "meta:\n  unit: GHz\ndata:\n  Q00: 5.0\n"
    )
    # Mounted where a Qubex deployment points CONFIG_PATH; only the manifest decides use.
    monkeypatch.setenv("CONFIG_PATH", str(root))
    return root


def _files(root: Path) -> set[Path]:
    return {path for path in root.rglob("*") if path.is_file()}


def test_chip_setup_is_skipped_even_with_a_mounted_tree(config_tree: Path) -> None:
    config_setup = ChipConfigSetup(config_base=config_tree)

    result = config_setup.create(chip_id="lab_chip", n_qubits=16)

    assert not config_setup.available
    assert config_setup.list_sources() == []
    assert result.status == "skipped"
    assert BACKEND in result.message
    assert not (config_tree / "lab_chip").exists()


def test_file_seed_import_is_refused_but_manual_import_works(init_db, config_tree: Path) -> None:
    service = SeedImportService()

    with pytest.raises(ValueError, match="no parameter files"):
        service.import_seeds(
            SeedImportRequest(chip_id="chip-1", source=SeedImportSource.BACKEND_PARAMS),
            "project",
            "tester",
        )
    result = service.import_seeds(
        SeedImportRequest(
            chip_id="chip-1",
            source=SeedImportSource.MANUAL,
            manual_data={"control_frequency": {"Q00": 5.1}},
        ),
        "project",
        "tester",
    )

    assert service.get_available_parameters("chip-1") == []
    assert result.imported_count == 1
    stored = QubitDocument.find_one({"chip_id": "chip-1", "qid": "0"}).run()
    assert stored is not None
    assert stored.data["control_frequency"]["value"] == 5.1


def test_manual_update_writes_only_the_database(
    init_db, config_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qdash.api.services.calibration_github_service.config_github_credentials_available",
        lambda: True,
    )

    def no_push(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("a database-only backend never publishes YAML")

    monkeypatch.setattr("qdash.api.services.calibration_github_service.push_config_files", no_push)
    for document in (
        ChipDocument(
            project_id="project",
            chip_id="chip-1",
            username="tester",
            size=16,
            system_info=SystemInfoModel(),
        ),
        QubitDocument(
            project_id="project",
            chip_id="chip-1",
            qid="4",
            username="tester",
            data={"readout_frequency": {"value": 9.0, "unit": "GHz"}},
            system_info=SystemInfoModel(),
        ),
    ):
        document.insert()
    service = ManualUpdateService()
    source = SimpleNamespace(task_id="source-task", name="CheckResonatorSpectroscopy")
    monkeypatch.setattr(service, "_validate_source_task", lambda *_args: source)
    files_before = {path: path.read_bytes() for path in _files(config_tree)}

    result = service.update_parameters(
        ManualParameterUpdateRequest(
            chip_id="chip-1",
            qid="4",
            source_task_id="source-task",
            parameters={"readout_frequency": {"value": 10.123, "unit": "GHz"}},
        ),
        "project",
        "tester",
    )

    stored = QubitDocument.find_one({"chip_id": "chip-1", "qid": "4"}).run()
    assert stored is not None
    assert stored.data["readout_frequency"]["value"] == 10.123
    assert result.github_sync.status == "disabled"
    assert {path: path.read_bytes() for path in _files(config_tree)} == files_before


def test_pipeline_preflight_accepts_a_non_qubex_mux_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    # MUX 0 lists qubits out of Qubex's slot order and qubit 4 is standalone.
    mapping = MuxMapping.from_groups(
        {0: ["1", "0", "2", "3"]}, known_qids=["0", "1", "2", "3", "4"]
    )
    chips = SimpleNamespace(find_by_id=lambda *_args: SimpleNamespace(topology_id="lab-5q"))
    monkeypatch.setattr(calibration_pipeline_service, "MongoChipRepository", lambda: chips)
    monkeypatch.setattr(
        calibration_pipeline_service, "resolve_topology_mux_mapping", lambda _id: mapping
    )
    problems: list[PipelineProblem] = []

    CalibrationPipelineService._validate_backend_mux_layout("project", "chip-1", BACKEND, problems)
    accepted = list(problems)
    CalibrationPipelineService._validate_backend_mux_layout("project", "chip-1", "qubex", problems)

    assert accepted == []
    [problem] = problems
    assert "the Qubex backend cannot drive the MUX layout of topology 'lab-5q'" in problem.message
    assert "Qubex requires every qubit to be in a MUX" in problem.message


@pytest.mark.asyncio
async def test_catalog_run_does_not_impose_a_session_readout_duration() -> None:
    execute = AsyncMock(return_value=SimpleNamespace())
    task = TaskInfo(
        name="LabTask",
        class_name="LabTask",
        task_type="qubit",
        file_path=f"{BACKEND}/lab_task.py",
        run_parameters={"readout_duration": {"value_type": "float"}},
    )

    await run_catalog_task(
        flow_service=SimpleNamespace(execute_single_task_from_snapshot=execute),  # ty: ignore[invalid-argument-type]
        task=task,
        backend_name=BACKEND,
        chip_id="chip-1",
        qid="0",
        username="tester",
        project_id="project",
        input_overrides={},
        run_overrides={"readout_duration": 512},
        update_calibration_parameters=False,
        update_params=False,
        reconfigure=False,
        execution_name="lab run",
    )

    assert execute.await_args is not None
    assert execute.await_args.kwargs["default_run_parameters"] is None


def test_source_access_inspects_no_qubex_packages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QDASH_SOURCE_DEPENDENCIES", raising=False)
    monkeypatch.setattr(source_access_service, "get_available_backends", lambda: [BACKEND])

    assert source_access_service._configured_dependencies() == ()


def test_source_access_collects_every_available_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default backend's packages come first, then those of the other backends."""
    monkeypatch.delenv("QDASH_SOURCE_DEPENDENCIES", raising=False)
    monkeypatch.setattr(source_access_service, "get_available_backends", lambda: ["qubex", BACKEND])

    dependencies = source_access_service._configured_dependencies()

    assert dependencies == ("qdash_qubex", "qubex", "qubecalib")


def test_source_access_skips_a_failing_default_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("QDASH_SOURCE_DEPENDENCIES", raising=False)
    monkeypatch.setenv("DEFAULT_BACKEND", "broken")
    monkeypatch.setattr(
        source_access_service, "get_available_backends", lambda: ["broken", "qubex"]
    )
    real = source_access_service.get_backend_manifest

    def manifest(backend: str | None = None) -> Any:
        if backend == "broken":
            raise ValueError("incompatible manifest")
        return real(backend)

    monkeypatch.setattr(source_access_service, "get_backend_manifest", manifest)

    assert source_access_service._configured_dependencies() == (
        "qdash_qubex",
        "qubex",
        "qubecalib",
    )


def test_services_resolve_a_named_backend_instead_of_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With qubex the default, a database-only second backend gets its own manifest."""
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    tree = tmp_path / "qubex-config"
    (tree / "chip-1").mkdir(parents=True)
    (tree / "chip-1" / "wiring.yaml").write_text("chip-1: []\n")
    monkeypatch.setenv("CONFIG_PATH", str(tree))
    mapping = MuxMapping.from_groups({0: ["0", "1", "2", "3"]}, known_qids=["0", "1", "2", "3"])

    default = load_chip_round_model("project", "chip-1", None, lambda: mapping)
    lab = load_chip_round_model("project", "chip-1", None, lambda: mapping, backend=BACKEND)

    assert default.wiring_applicable
    assert not lab.wiring_applicable
    with pytest.raises(ValueError, match=f"'{BACKEND}' backend has no parameter files"):
        SeedImportService(backend=BACKEND)._seed_import_spec()
    assert SeedImportService(backend="qubex")._seed_import_spec() is not None
