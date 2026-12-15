"""Opt-in validation faults of the Qubex emulator backend."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from qdash.plugin_sdk import BaseBackend, TaskRunHookCapability
from qdash.workflow.backends.adapters import run_before_task_hook
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash_qubex.config.paths import QubexPaths
from qdash_qubex_emulator.backend import QubexEmulatorBackend
from qdash_qubex_emulator.backend.faults import (
    FAULT_INJECTION_ENV,
    MAX_FAULT_LIFETIME,
    EmulatorValidationFault,
    fault_file_path,
    load_fault,
    raise_validation_fault,
)

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
ENABLED = {FAULT_INJECTION_ENV: "1"}


def write_fault(chip_dir: Path, **overrides: Any) -> Path:
    data: dict[str, Any] = {
        "fault_id": "fault-1",
        "chip_id": "val-chip",
        "qid": "4",
        "task_name": "CheckT1",
        "expires_at": (NOW + timedelta(minutes=10)).isoformat(),
    }
    data.update(overrides)
    path = fault_file_path(chip_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def fire(
    chip_dir: Path, *, env: dict[str, str] = ENABLED, task: str = "CheckT1", qid: str = "4"
) -> None:
    raise_validation_fault(
        chip_dir=chip_dir, chip_id="val-chip", task_name=task, qid=qid, env=env, now=NOW
    )


def test_matching_fault_fails_the_run_and_names_itself(tmp_path: Path) -> None:
    write_fault(tmp_path)
    with pytest.raises(EmulatorValidationFault, match="validation fault fault-1") as caught:
        fire(tmp_path)
    assert "injected" in str(caught.value)


def test_no_fault_without_opt_in_environment(tmp_path: Path) -> None:
    write_fault(tmp_path)
    fire(tmp_path, env={})
    fire(tmp_path, env={FAULT_INJECTION_ENV: "true"})


@pytest.mark.parametrize(("task", "qid"), [("CheckRabi", "4"), ("CheckT1", "5")])
def test_fault_only_fails_the_named_task_and_qubit(tmp_path: Path, task: str, qid: str) -> None:
    write_fault(tmp_path)
    fire(tmp_path, task=task, qid=qid)


def test_fault_for_another_chip_does_not_fire(tmp_path: Path) -> None:
    write_fault(tmp_path, chip_id="other-chip")
    fire(tmp_path)


@pytest.mark.parametrize(
    "expires_at",
    [
        (NOW - timedelta(seconds=1)).isoformat(),
        (NOW + MAX_FAULT_LIFETIME + timedelta(seconds=1)).isoformat(),
        "2026-11-22T12:10:00",  # no time zone
        "soon",
        3600,
    ],
)
def test_stale_unbounded_or_malformed_expiry_disables_the_fault(
    tmp_path: Path, expires_at: object
) -> None:
    write_fault(tmp_path, expires_at=expires_at)
    assert load_fault(tmp_path, env=ENABLED, now=NOW) is None
    fire(tmp_path)


def test_malformed_file_disables_the_fault(tmp_path: Path) -> None:
    path = fault_file_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    fire(tmp_path)
    path.write_text(json.dumps(["CheckT1"]), encoding="utf-8")
    fire(tmp_path)
    write_fault(tmp_path, qid=4)
    fire(tmp_path)


def test_missing_file_is_no_fault(tmp_path: Path) -> None:
    assert load_fault(tmp_path, env=ENABLED, now=NOW) is None


def test_emulator_backend_reads_the_fault_of_its_chip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = QubexPaths(config_base=tmp_path)
    monkeypatch.setattr("qdash_qubex_emulator.backend.capabilities.get_qubex_paths", lambda: paths)
    monkeypatch.setenv(FAULT_INJECTION_ENV, "1")
    write_fault(
        paths.chip_dir("val-chip"),
        expires_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
    )
    backend = QubexEmulatorBackend({"chip_id": "val-chip"})
    run_before_task_hook(backend, "CheckRabi", "4")
    with pytest.raises(EmulatorValidationFault):
        run_before_task_hook(backend, "CheckT1", "4")
    run_before_task_hook(QubexEmulatorBackend({"chip_id": "another"}), "CheckT1", "4")


def test_emulator_backend_offers_its_fault_check_as_a_capability() -> None:
    backend = QubexEmulatorBackend({"chip_id": "val-chip"})

    assert backend.has_capability(TaskRunHookCapability)
    assert not BaseBackend.capabilities


class _Task:
    def __init__(self) -> None:
        self.ran = False

    def get_name(self) -> str:
        return "CheckT1"

    def run(self, backend: object, qid: str) -> None:
        self.ran = True


class _RefusingBackend:
    name = "qubex_emulator"

    def before_task_run(self, task_name: str, qid: str) -> None:
        raise EmulatorValidationFault(f"{task_name}:{qid}")


class _PlainBackend:
    name = "qubex"


def test_executor_asks_the_backend_before_the_task_measures() -> None:
    executor = TaskExecutor.__new__(TaskExecutor)
    # The stand-ins implement only the members _run_task touches.
    task: Any = _Task()
    refusing: Any = _RefusingBackend()
    plain: Any = _PlainBackend()
    with pytest.raises(EmulatorValidationFault, match="CheckT1:4"):
        executor._run_task(task, refusing, "4")
    assert task.ran is False
    executor._run_task(task, plain, "4")
    assert task.ran is True
