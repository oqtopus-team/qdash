"""Qubex emulator chip preset configuration, target resolution, and template scheduling."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.project import ProjectDocument
from qdash.dbmodel.project_membership import ProjectMembershipDocument
from qdash.dbmodel.user import UserDocument
from qdash_qubex_emulator.device import (
    EMULATOR_DEVICE_MUXES,
    EMULATOR_DEVICE_QUBITS,
    EMULATOR_QUBIT_FREQUENCIES,
    EMULATOR_READOUT_FREQUENCIES,
    emulator_device_value,
)
from qdash_qubex_emulator.templates.qubex_emulator import QUBEX_EMULATOR_CALIBRATION_TASKS
from tests.qdash.workflow.calibration_session_fake import install_fake_session

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[3]
PARAMS_TEMPLATES = REPO_ROOT / "config" / "domain" / "qubex-params"
CONFIG_TEMPLATES = REPO_ROOT / "config" / "domain" / "qubex-config"
CHIP_ID = "emu-16q"
PROJECT_ID = "fake_project"
USERNAME = "alice"
HEADERS = {"Authorization": "Bearer fake_token", "X-Project-Id": PROJECT_ID}


@pytest.fixture
def project(init_db: Any) -> None:
    user = UserDocument(
        username=USERNAME,
        hashed_password="hashed",
        access_token="fake_token",
        default_project_id=PROJECT_ID,
        system_info=SystemInfoModel(),
    )
    user.insert()
    ProjectDocument(
        project_id=PROJECT_ID,
        name="Fake Project",
        owner_user_id=user.user_id,
        owner_username=USERNAME,
    ).insert()
    ProjectMembershipDocument(
        project_id=PROJECT_ID,
        user_id=user.user_id,
        username=USERNAME,
        role=ProjectRole.OWNER,
        status="active",
        invited_by_user_id=user.user_id,
        invited_by=USERNAME,
    ).insert()


@pytest.fixture
def emulator_deployment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A Qubex emulator deployment whose API and workflow share one temporary config tree."""
    from qdash.api.dependencies import get_chip_config_scaffolder
    from qdash.api.main import app
    from qdash.api.services.chip import ChipConfigScaffolder
    from qdash.workflow import paths as workflow_paths
    from qdash.workflow.engine import task_runner
    from qdash_qubex.config import paths as qubex_paths

    config_root = tmp_path / "qubex-config"
    config_root.mkdir()
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
    monkeypatch.chdir(tmp_path)
    app.dependency_overrides[get_chip_config_scaffolder] = lambda: ChipConfigScaffolder(
        config_base=config_root,
        templates_dir=PARAMS_TEMPLATES,
        config_templates_dir=CONFIG_TEMPLATES,
    )
    monkeypatch.setattr(
        qubex_paths, "_default_qubex_paths", qubex_paths.QubexPaths(config_base=config_root)
    )
    monkeypatch.setattr(
        workflow_paths,
        "_default_resolver",
        workflow_paths.PathResolver(calib_data_base=tmp_path / "calib_data"),
    )
    # The suite's Prefect stub leaves tasks as plain functions without ``with_options``.
    for run_task in (
        task_runner.execute_dynamic_task_by_qid_service,
        task_runner.execute_dynamic_task_batch_service,
    ):
        monkeypatch.setattr(
            run_task, "with_options", lambda _task=run_task, **_: _task, raising=False
        )
    yield config_root
    app.dependency_overrides.pop(get_chip_config_scaffolder, None)


def _create_emulator_chip(client: TestClient) -> dict[str, Any]:
    sources = client.get("/chips/config-sources", headers=HEADERS)
    assert sources.status_code == 200
    [preset] = sources.json()["presets"]
    assert preset["preset_id"] == "qubex_emulator"
    assert preset["workflow_template_id"] == "qubex_emulator_calibration"

    response = client.post(
        "/chips",
        headers=HEADERS,
        json={
            "chip_id": CHIP_ID,
            "size": preset["n_qubits"],
            "topology_id": preset["topology_id"],
            "config": {"preset": "qubex_emulator"},
        },
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_generated_configuration_describes_the_simulated_device(
    project: None, emulator_deployment: Path, test_client: TestClient
) -> None:
    config_loader = pytest.importorskip("qubex.system.config_loader")

    body = _create_emulator_chip(test_client)
    assert body["config"]["status"] == "created"
    assert body["config"]["preset"] == "qubex_emulator"
    assert body["size"] == EMULATOR_DEVICE_QUBITS == 16
    assert body["topology_id"] == "square-lattice-mux-16"

    chip_dir = emulator_deployment / CHIP_ID
    for name in ("chip.yaml", "system.yaml", "wiring.yaml", "box.yaml", "skew.yaml"):
        assert "VIRTUAL HARDWARE" in (chip_dir / "config" / name).read_text(encoding="utf-8")

    loader = config_loader.ConfigLoader(
        system_id=CHIP_ID,
        config_dir=chip_dir / "config",
        params_dir=chip_dir / "params",
    )
    system = loader.get_experiment_system()
    qubits = list(system.quantum_system.qubits)
    assert [qubit.label for qubit in qubits] == [
        f"Q{index:02d}" for index in range(EMULATOR_DEVICE_QUBITS)
    ]
    for index, qubit in enumerate(qubits):
        assert qubit.control_frequency_ge == pytest.approx(
            emulator_device_value(EMULATOR_QUBIT_FREQUENCIES, index)
        )
    resonators = list(system.quantum_system.resonators)
    assert len(resonators) == EMULATOR_DEVICE_QUBITS
    for index, resonator in enumerate(resonators):
        assert resonator.readout_frequency == pytest.approx(
            emulator_device_value(EMULATOR_READOUT_FREQUENCIES, index)
        )
    assert len(list(system.quantum_system.muxes)) == EMULATOR_DEVICE_MUXES
    boxes = list(system.control_system.boxes)
    assert len(boxes) == EMULATOR_DEVICE_MUXES
    assert all(box.address.startswith("192.0.2.") for box in boxes)


def test_every_mux_resolves_to_its_four_qubits(
    project: None, emulator_deployment: Path, test_client: TestClient
) -> None:
    from qdash.workflow.service.targets import MuxTargets

    _create_emulator_chip(test_client)

    for mux in range(EMULATOR_DEVICE_MUXES):
        expected = sorted(str(qid) for qid in range(4 * mux, 4 * mux + 4))
        assert MuxTargets(mux_ids=[mux]).to_qids(CHIP_ID) == expected
    all_qids = MuxTargets(mux_ids=list(range(EMULATOR_DEVICE_MUXES))).to_qids(CHIP_ID)
    assert sorted(all_qids, key=int) == [str(qid) for qid in range(EMULATOR_DEVICE_QUBITS)]


def test_a_high_numbered_subset_simulates_the_same_device(
    project: None, emulator_deployment: Path, test_client: TestClient
) -> None:
    """A session on the last MUX sees the parameters the full device gives those qubits."""
    from qdash_qubex_emulator.backend.simulator import QubexEmulatorExperiment

    _create_emulator_chip(test_client)
    full = QubexEmulatorExperiment(qubits=list(range(EMULATOR_DEVICE_QUBITS)))
    subset = QubexEmulatorExperiment(qubits=[13, 15])
    for qubit in (13, 15):
        label = f"Q{qubit:02d}"
        frequency = emulator_device_value(EMULATOR_QUBIT_FREQUENCIES, qubit)
        assert subset.get_target(label).frequency == pytest.approx(frequency)
        assert full.get_target(label).frequency == subset.get_target(label).frequency
        assert subset.get_target(f"R{label}").frequency == pytest.approx(
            emulator_device_value(EMULATOR_READOUT_FREQUENCIES, qubit)
        )


def test_qubex_fits_never_open_a_browser_during_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Qubex's fits show their figure by default; tests must not wait on a browser to fetch it."""
    import numpy as np
    from plotly.io import _base_renderers
    from qubex.analysis import fitting

    opened: list[Any] = []
    monkeypatch.setattr(
        _base_renderers, "open_html_in_browser", lambda *args, **kwargs: opened.append(args)
    )
    times = np.arange(0, 200, 4, dtype=np.float64)
    data = (0.5 * np.cos(2 * np.pi * 0.0125 * times) + 0.5j).astype(np.complex64)

    fitting.fit_rabi(target="Q00", times=times, data=data)

    assert opened == []


class _RecordingStageSession:
    """The parts of ExecutionRuntime the scheduled one-qubit strategy reads."""

    def __init__(self) -> None:
        self.username = USERNAME
        self.chip_id = CHIP_ID
        self.backend_name = "qubex_emulator"
        self.project_id = PROJECT_ID
        self.execution_id = "exec-1"
        self.default_run_parameters: dict[str, Any] = {}
        self.task_parameters: dict[str, Any] = {}
        self.tags: list[str] = []
        self.flow_name = "qubex_emulator_calibration"
        self.note = None
        self.stage_results: dict[str, Any] = {}

    def worker_spec(self) -> Any:
        from qdash.common.mux_mapping import MuxMappingSnapshot
        from qdash.workflow.service._internal.settings import (
            RuntimeSettings,
            WorkerLease,
            WorkerSpec,
        )

        return WorkerSpec(
            settings=RuntimeSettings(
                username=USERNAME,
                chip_id=CHIP_ID,
                project_id=PROJECT_ID,
                backend_name="qubex_emulator",
            ).for_worker(),
            lease=WorkerLease(execution_id=self.execution_id),
            # Pinned from the owner, as ExecutionRuntime.worker_spec does.
            mux_mapping=MuxMappingSnapshot.of(self.mux_mapping),
        )

    @property
    def mux_mapping(self) -> Any:
        """The created chip's topology mapping, resolved as ExecutionRuntime does."""
        from qdash.repository.chip_mux_mapping import resolve_chip_mux_mapping

        return resolve_chip_mux_mapping(self.project_id, self.chip_id)

    def record_stage_result(self, stage_name: str, result: dict[str, Any]) -> None:
        self.stage_results[stage_name] = result


def _template_run(monkeypatch: pytest.MonkeyPatch, **params: Any) -> tuple[Any, Any]:
    """The targets and the single step the Qubex Emulator Calibration template builds."""
    from qdash_qubex_emulator.templates import qubex_emulator

    fake = install_fake_session(monkeypatch, qubex_emulator)
    original_run = fake.run

    def run_one_step(self: Any, *args: Any, **kwargs: Any) -> tuple[Any, Any]:
        recorded = original_run(self, *args, **kwargs)
        [step] = recorded["steps"]
        return recorded["targets"], step

    monkeypatch.setattr(fake, "run", run_one_step)
    result: tuple[Any, Any] = qubex_emulator.qubex_emulator_calibration(
        username=USERNAME, chip_id=CHIP_ID, **params
    )
    return result


def _mux_qids(mux: int) -> list[str]:
    return [str(4 * mux + offset) for offset in range(4)]


@pytest.mark.parametrize(
    ("params", "expected_muxes", "excluded"),
    [
        ({}, list(range(EMULATOR_DEVICE_MUXES)), set()),
        ({"mux_ids": [1, 3]}, [1, 3], set()),
        ({"mux_ids": [1, 3], "exclude_qids": ["13"]}, [1, 3], {"13"}),
        # Qubit IDs passed by older callers do not change the MUX selection.
        ({"mux_ids": [3], "qids": ["0", "1"]}, [3], set()),
    ],
    ids=["default-all-mux", "mux1-3", "mux1-3-exclude-13", "qids-ignored"],
)
def test_the_template_runs_through_the_hardware_box_scheduler(
    project: None,
    emulator_deployment: Path,
    test_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, Any],
    expected_muxes: list[int],
    excluded: set[str],
) -> None:
    """The emulator template's MUX targets go through the scheduler the hardware templates use.

    The emulator preset wires each MUX to its own QuEL-1 A box, so the box-aware scheduler puts
    every selected MUX in one Box A stage as its own parallel group, with the MUX's qubits in
    order inside the group, exactly as it would for a hardware chip with that wiring.
    """
    from qdash.workflow.engine import OneQubitScheduler
    from qdash.workflow.service import strategy
    from qdash.workflow.service.steps.pipeline import StepContext
    from qdash_qubex.config.paths import get_qubex_paths

    _create_emulator_chip(test_client)
    targets, step = _template_run(monkeypatch, **params)
    assert step.execution_mode == "parallel_by_mux"

    expected_groups = [
        [qid for qid in _mux_qids(mux) if qid not in excluded] for mux in expected_muxes
    ]
    assert sorted(targets.to_qids(CHIP_ID), key=int) == [
        qid for group in expected_groups for qid in group
    ]

    # The schedule the hardware scheduler derives from the generated wiring.
    schedule = OneQubitScheduler(
        chip_id=CHIP_ID, wiring_config_path=str(get_qubex_paths().wiring_yaml(CHIP_ID))
    ).generate_from_mux(mux_ids=targets.mux_ids, exclude_qids=targets.exclude_qids)
    [stage] = schedule.stages
    assert stage.box_type == "A"
    assert stage.mux_ids == set(expected_muxes)
    assert stage.parallel_groups == expected_groups

    # Executing the step hands exactly those MUX groups to the parallel MUX runner.
    calls: list[list[list[str]]] = []

    def _record_mux_run(
        mux_groups: list[list[str]], plan: Any, worker: Any, **_: Any
    ) -> dict[str, Any]:
        calls.append(mux_groups)
        assert plan.task_names() == [call.name for call in QUBEX_EMULATOR_CALIBRATION_TASKS]
        assert plan.step_id == "calibration"
        assert worker.settings.backend_name == "qubex_emulator"
        return {qid: {"status": "success"} for group in mux_groups for qid in group}

    monkeypatch.setattr(strategy, "run_mux_calibrations_parallel", _record_mux_run)
    session = _RecordingStageSession()
    ctx = step.execute(session, targets, StepContext())

    assert calls == [expected_groups]
    assert list(session.stage_results) == ["1q_parallel_by_mux"]
    assert sorted(ctx.step_results["calibration"].successful_qids(), key=int) == [
        qid for group in expected_groups for qid in group
    ]
