"""Invalid topology targets and manual rounds are rejected before task execution."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from qdash.common.mux_mapping import MuxMappingError
from qdash.datamodel.task_call import TaskCall
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.execution_lock import MongoExecutionLockRepository
from tests.qdash.workflow.test_qubex_emulator_chip_preset import CHIP_ID as PRESET_CHIP_ID
from tests.qdash.workflow.test_qubex_emulator_chip_preset import (  # noqa: F401 - pytest fixtures
    HEADERS,
    PROJECT_ID,
    USERNAME,
    _create_emulator_chip,
    emulator_deployment,
    project,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient

    from qdash.workflow.service._internal.runtime import CalibrationRuntime

REPO_ROOT = Path(__file__).resolve().parents[3]
PUBLIC_TOPOLOGIES = REPO_ROOT / "config" / "domain" / "topologies"

CHIP = "topology-chip"
SPARSE_TOPOLOGY_ID = "synthetic-sparse-permuted"
# Invented for these tests. MUX IDs are sparse and declared out of order; members are permuted
# (slot 0 is not the lowest qubit), partial (MUX 1 skips 5, MUX 3 has two qubits) and need not
# follow ``qid // 4``. Qubits 5, 0 and 1 are standalone; any other qubit is unknown.
SPARSE_MUXES: dict[int, list[int]] = {
    3: [13, 12],
    2: [10, 8, 11, 9],
    1: [6, 4, 7],
}
SPARSE_QUBITS = sorted({q for members in SPARSE_MUXES.values() for q in members} | {0, 1, 5})
SPARSE_COUPLINGS = [[6, 4], [4, 5], [5, 7], [10, 8], [0, 1], [13, 12], [7, 13]]

QUBIT_TASKS = [TaskCall(name="QubexEmulatorBringUp"), TaskCall(name="CheckRabi")]


def _write_sparse_topology(directory: Path) -> None:
    qubits = {qid: {"row": index // 4, "col": index % 4} for index, qid in enumerate(SPARSE_QUBITS)}
    data = {
        "id": SPARSE_TOPOLOGY_ID,
        "name": "Synthetic sparse permuted MUXes",
        "grid_size": 4,
        # The emulator preset scaffolds a 16-qubit chip; this template defines only some of them.
        "num_qubits": 16,
        "muxes": SPARSE_MUXES,
        "qubits": qubits,
        "couplings": SPARSE_COUPLINGS,
    }
    (directory / f"{SPARSE_TOPOLOGY_ID}.yaml").write_text(
        yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
    )


@pytest.fixture
def topologies(
    tmp_path: Path,
    emulator_deployment: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Path]:
    """The public bundled templates plus the synthetic one, in a temporary directory.

    The execution lock reads ``wiring.yaml`` through ``CONFIG_PATH``, as a deployment does;
    point it at the same temporary configuration tree the workflow uses.
    """
    from qdash.common.config import topology

    monkeypatch.setenv("CONFIG_PATH", str(emulator_deployment))
    directory = tmp_path / "topologies"
    directory.mkdir()
    for path in PUBLIC_TOPOLOGIES.glob("*.yaml"):
        shutil.copy(path, directory / path.name)
    _write_sparse_topology(directory)
    monkeypatch.setattr(topology, "_topologies_dir", lambda: directory)
    topology.load_topology.cache_clear()
    yield directory
    topology.load_topology.cache_clear()


@pytest.fixture
def lock_claims(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every execution lock claim, recorded while the real repository takes it."""
    claims: list[dict[str, Any]] = []
    original = MongoExecutionLockRepository.try_lock

    def recording(self: Any, /, **kwargs: Any) -> bool:
        claims.append(kwargs)
        result: bool = original(self, **kwargs)
        return result

    monkeypatch.setattr(MongoExecutionLockRepository, "try_lock", recording)
    return claims


def _fake_chip(client: TestClient, topology_id: str, *, size: int = 16) -> None:
    """Create ``CHIP`` through the API with ``topology_id``, as the Create Chip dialog does.

    The emulator preset only scaffolds the public 16-qubit topology, so a 16-qubit chip first gets
    the preset chip and then copies its virtual wiring (4 MUXes with four control ports
    each), the way a user starts a chip from an existing system. Other sizes get an empty
    configuration directory, which a chip without MUXes never reads.
    """
    config: dict[str, Any] = {"create": True}
    if size == 16:
        _create_emulator_chip(client)
        config = {"source_system_id": PRESET_CHIP_ID}
    response = client.post(
        "/chips",
        headers=HEADERS,
        json={"chip_id": CHIP, "size": size, "topology_id": topology_id, "config": config},
    )
    assert response.status_code == 200, response.text
    assert response.json()["topology_id"] == topology_id


def _session() -> CalibrationRuntime:
    from qdash.workflow.service._internal.runtime import CalibrationRuntime
    from qdash.workflow.service._internal.settings import GitHubPolicy, RuntimeSettings

    return CalibrationRuntime(
        RuntimeSettings(
            username=USERNAME,
            chip_id=CHIP,
            project_id=PROJECT_ID,
            backend_name="qubex_emulator",
            flow_name="topology_check",
            github=GitHubPolicy.disabled(),
        )
    )


def _run_spec(targets: dict[str, Any], step: dict[str, Any]) -> Any:
    """Run a spec of ``step`` on ``targets`` as Workflow Core V2 runs it."""
    from qdash.datamodel.calibration_spec import CalibrationSpec
    from qdash.workflow.service._internal.execution.v2_service_runner import run_spec_steps
    from qdash.workflow.service._internal.spec_builder import build_steps, build_targets

    spec = CalibrationSpec.model_validate({"spec_version": 3, "targets": targets, "steps": [step]})
    return run_spec_steps(_session(), spec, build_targets(spec), build_steps(spec))


def _results() -> dict[tuple[str, str], TaskResultHistoryDocument]:
    results = TaskResultHistoryDocument.find({"project_id": PROJECT_ID, "chip_id": CHIP}).run()
    return {(result.name, result.qid): result for result in results}


def _record_fake_connects(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The qubit labels of every ``QubexEmulatorExperiment`` connected from now on."""
    from qdash_qubex_emulator.backend.simulator import QubexEmulatorExperiment

    connected: list[Any] = []
    connect = QubexEmulatorExperiment.connect

    def recording(self: QubexEmulatorExperiment, *args: Any, **kwargs: Any) -> Any:
        connected.append(tuple(self.qubit_labels))
        return connect(self, *args, **kwargs)

    monkeypatch.setattr(QubexEmulatorExperiment, "connect", recording)
    return connected


@pytest.mark.parametrize(
    ("task_name", "target", "batch"),
    [
        ("QubexEmulatorBringUp", "14", False),
        ("QubexEmulatorBringUp", "15", True),
        ("CheckRabi", "4-14", False),
    ],
    ids=["unknown-single", "unknown-batch", "unknown-coupling"],
)
def test_unknown_targets_are_rejected_before_the_emulator_backend_runs(
    project: None,  # noqa: F811
    emulator_deployment: Path,  # noqa: F811
    topologies: Path,
    test_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    task_name: str,
    target: str,
    batch: bool,
) -> None:
    """Qubits the topology does not define never reach the runner or the simulator.

    The emulator chip's wiring and the legacy layout both cover qubits 14 and 15, so only the
    topology check can stop them.
    """
    _fake_chip(test_client, SPARSE_TOPOLOGY_ID)
    session = _session()

    with session.owned_execution(["4"]):
        connected = _record_fake_connects(monkeypatch)
        executed: list[Any] = []
        runner = session._runner
        assert runner is not None
        for method in ("run_task", "run_task_batch"):
            original = getattr(runner, method)

            def recording(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
                executed.append(args)
                return _original(*args, **kwargs)

            monkeypatch.setattr(runner, method, recording)

        def execute() -> None:
            if batch:
                session.execute_task_batch(task_name, ["4", target])
            else:
                session.execute_task(task_name, target)

        with pytest.raises(MuxMappingError, match="not defined in the chip topology"):
            execute()
        assert executed == []
        assert connected == []
    assert (task_name, target) not in _results()


def test_unknown_mux_targets_are_rejected_before_any_execution(
    project: None,  # noqa: F811
    emulator_deployment: Path,  # noqa: F811
    topologies: Path,
    test_client: TestClient,
    lock_claims: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MUX 0 exists in the wiring and in the legacy layout, but not in this topology."""
    _fake_chip(test_client, SPARSE_TOPOLOGY_ID)
    connected = _record_fake_connects(monkeypatch)

    with pytest.raises(MuxMappingError, match="MUX 0"):
        _run_spec(
            {"mux_ids": [0, 1]},
            {
                "type": "OneQubit",
                "step_id": "check",
                "execution_mode": "parallel_by_mux",
                "tasks": [{"name": call.name} for call in QUBIT_TASKS],
            },
        )

    assert connected == []
    assert lock_claims == []
    assert _results() == {}


@pytest.mark.parametrize(
    ("targets", "written", "reason"),
    [
        # 6 is in MUX 1 and 0 is standalone; qid // 4 would put 0 in MUX 0.
        (["6", "0", "4"], [["6", "0"], ["4"]], "0 is standalone"),
        # 6 and 4 are both members of MUX 1.
        (["6", "4"], [["6", "4"]], "share MUX 1"),
    ],
)
def test_manual_rounds_against_the_topology_fail_before_any_hardware(
    project: None,  # noqa: F811
    emulator_deployment: Path,  # noqa: F811
    topologies: Path,
    test_client: TestClient,
    lock_claims: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    targets: list[str],
    written: list[list[str]],
    reason: str,
) -> None:
    from qdash.common.manual_rounds import ManualRoundsError

    _fake_chip(test_client, SPARSE_TOPOLOGY_ID)
    connected = _record_fake_connects(monkeypatch)
    step = {
        "type": "OneQubit",
        "step_id": "check",
        "execution_mode": "manual",
        "rounds": written,
        "tasks": [{"name": call.name} for call in QUBIT_TASKS],
    }

    with pytest.raises(ManualRoundsError, match=reason):
        _run_spec({"qids": targets}, step)

    assert connected == []
    assert lock_claims == []
    assert _results() == {}


def test_manual_pair_rounds_keep_standalone_pairs_alone(
    project: None,  # noqa: F811
    emulator_deployment: Path,  # noqa: F811
    topologies: Path,
    test_client: TestClient,
    lock_claims: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """0-1 joins two standalone qubits: the CR scheduler never groups it, nor may a round."""
    from qdash.common.manual_rounds import ManualRoundsError

    _fake_chip(test_client, SPARSE_TOPOLOGY_ID)
    connected = _record_fake_connects(monkeypatch)
    step = {
        "type": "TwoQubit",
        "step_id": "cr",
        "tasks": [{"name": "CheckCrossResonance"}],
        "execution_mode": "manual",
        "rounds": [[["10", "8"], ["0", "1"]]],
    }

    with pytest.raises(ManualRoundsError, match="0-1 uses standalone qubit 0, 1"):
        _run_spec({"qids": ["10", "8", "0", "1"]}, step)

    assert connected == []
    assert lock_claims == []
