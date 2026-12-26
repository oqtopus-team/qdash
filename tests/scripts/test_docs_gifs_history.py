"""What the first-calibration docs GIF macros delete from the database and from disk."""

import importlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from qdash.workflow import paths

ROOT = Path(__file__).resolve().parents[2] / "scripts/docs_gifs"
PROJECT = "mine"
CHIP = "demo-64q"
DAY = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def history(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Import the module that holds the code sent to the worker."""
    monkeypatch.syspath_prepend(str(ROOT / "lib"))
    monkeypatch.syspath_prepend(str(ROOT / "pages/user-guide/first-calibration"))
    module = importlib.import_module("_history")
    for name in ("_history", "demo_chip", "common"):
        sys.modules.pop(name, None)
    return module


@pytest.fixture
def worker(init_db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Run worker code against the test database, with result files under ``tmp_path``."""
    monkeypatch.setattr("qdash.dbmodel.initialize.initialize", lambda: None)
    monkeypatch.setattr(paths, "_default_resolver", paths.PathResolver(calib_data_base=tmp_path))
    monkeypatch.setattr("time.sleep", lambda _: None)

    def run(code: str, **payload: Any) -> None:
        payload = {"project_id": PROJECT, "chip_id": CHIP, **payload}
        exec(code, {"payload": payload, "json": json})  # noqa: S102 - the macros' own code.

    return run


def add_run(db: Any, files: Path, number: int, chip: str = CHIP, project: str = PROJECT) -> None:
    """Store what one run on day ``number`` leaves, closing the current parameter version."""
    execution = f"202612{number:02d}-000"
    started = DAY + timedelta(days=number)
    owner = {"project_id": project, "chip_id": chip}
    run = {**owner, "execution_id": execution}
    dated = {**owner, "recorded_date": execution[:8]}
    version = {"parameter_name": "t1", "qid": "0"}
    db.parameter_versions.update_many(
        {"project_id": project, **version, "valid_until": None}, {"$set": {"valid_until": started}}
    )
    db.parameter_versions.insert_one(
        {
            **run,
            **version,
            "entity_id": execution,
            "version": number,
            "valid_from": started,
            "valid_until": None,
        }
    )
    db.provenance_relations.insert_one(
        {"project_id": project, "execution_id": execution, "relation_id": execution}
    )
    db.provenance_activities.insert_one({**run, "activity_id": execution})
    db.task_result_history.insert_one({**run, "task_id": execution})
    db.qubit_history.insert_one({**dated, "qid": "0"})
    db.chip_history.insert_one(dated)
    session = {"calibration_session_id": f"session-{number}"}
    db.calibration_sessions.insert_one({**owner, **session})
    db.calibration_pipeline_runs.insert_one(
        {**run, **session, "run_id": execution, "idempotency_scope": execution}
    )
    db.execution_history.insert_one(run)
    folder = files / "projects" / project / "chips" / chip / "executions" / execution[:8] / "000"
    folder.mkdir(parents=True)
    (folder / "figure.png").touch()


def snapshot(db: Any, files: Path) -> tuple[dict[str, Any], set[Path]]:
    """Return every stored record and file."""
    records = {name: list(db[name].find()) for name in db.list_collection_names()}
    return (
        {name: found for name, found in records.items() if found},
        {path for path in files.rglob("*") if path.is_file()},
    )


@pytest.mark.parametrize("earlier_chip", [CHIP, "64Q"])
def test_restores_the_state_before_the_demo_runs(
    history: ModuleType,
    worker: Any,
    init_db: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    earlier_chip: str,
) -> None:
    add_run(init_db, tmp_path, 1, project="other")
    add_run(init_db, tmp_path, 2, chip=earlier_chip)
    before = snapshot(init_db, tmp_path)
    worker(history.LIST_CODE)
    keep = json.loads(capsys.readouterr().out.splitlines()[-1])

    add_run(init_db, tmp_path, 3)
    add_run(init_db, tmp_path, 4)
    worker(history.DELETE_CODE, keep=keep)

    assert snapshot(init_db, tmp_path) == before
    assert "history of 2 demo runs" in capsys.readouterr().out


def test_does_not_reopen_a_version_that_a_later_run_replaced(
    history: ModuleType, worker: Any, init_db: Any, tmp_path: Path
) -> None:
    add_run(init_db, tmp_path, 1, chip="64Q")
    add_run(init_db, tmp_path, 2)
    add_run(init_db, tmp_path, 3, chip="64Q")

    worker(history.DELETE_CODE, keep={"executions": [], "sessions": [], "dates": []})

    current = list(init_db.parameter_versions.find({"valid_until": None}))
    assert [version["execution_id"] for version in current] == ["20261203-000"]
